#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
하드코딩 자막 추출기 (Hardsub Extractor)

유튜브 링크나 영상 파일(mp4 등)에서 '화면에 박혀 있는' 자막을 OCR로 읽어
Word(.docx) 문서로 저장합니다. (필요하면 .srt / .txt도 함께 저장)

사용법
  - 창 화면으로 실행:   python hardsub_extractor.py
  - 명령줄로 실행:      python hardsub_extractor.py "영상.mp4" --top 75 --bottom 100
                        python hardsub_extractor.py "https://www.youtube.com/watch?v=..."
"""

import argparse
import base64
import collections
import difflib
import os
import queue
import re
import sys
import tempfile
import threading
import traceback
from dataclasses import dataclass, field

FROZEN = getattr(sys, "frozen", False)   # exe로 실행 중인지

# exe(창 모드)에서는 sys.stdout/stderr가 없어서 일부 라이브러리가 출력하다 멈춤 → 빈 출력으로 대체
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def bundled_model_dir():
    """exe 안에 함께 넣은 OCR 모델 폴더 (없으면 None)"""
    if FROZEN:
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        p = os.path.join(base, "models")
        if os.path.isdir(p):
            return p
    return None


# ─────────────────────────────────────────────────────────────
# 설정
# ─────────────────────────────────────────────────────────────
@dataclass
class Options:
    top: float = 75.0          # 자막 영역 위쪽 경계 (화면 높이 대비 %)
    bottom: float = 100.0      # 자막 영역 아래쪽 경계 (%)
    left: float = 0.0          # 자막 영역 왼쪽 경계 (화면 너비 대비 %)
    right: float = 100.0       # 자막 영역 오른쪽 경계 (%)
    interval: float = 0.5      # 몇 초마다 화면을 확인할지
    langs: list = field(default_factory=lambda: ["ko", "en"])
    min_conf: float = 0.3      # 이보다 신뢰도가 낮은 OCR 결과는 버림
    min_chars: int = 2         # 글자 수(공백·기호 제외)가 이보다 적으면 버림
    similarity: float = 0.7    # 이 이상 비슷하면 같은 자막으로 간주
    change_threshold: float = 0.002  # 자막 영역 픽셀 변화가 이보다 작으면 OCR 생략
    timestamps: bool = True    # 문서에 타임스탬프 넣기
    save_srt: bool = False
    save_txt: bool = False
    use_gpu: bool = True       # GPU가 있으면 사용
    out_dir: str = ""


# ─────────────────────────────────────────────────────────────
# 유틸리티
# ─────────────────────────────────────────────────────────────
def fmt_time(sec, srt=False):
    ms = int(round(max(sec, 0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    if srt:
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    return f"{h:02d}:{m:02d}:{s:02d}"


def is_url(s):
    return bool(re.match(r"^https?://", s.strip(), re.I))


def safe_filename(name, max_len=80):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip(" ._")
    return (name or "video")[:max_len]


def default_out_dir():
    for cand in ("~/Downloads", "~/다운로드", "~/Desktop", "~"):
        p = os.path.expanduser(cand)
        if os.path.isdir(p):
            return p
    return os.getcwd()


def norm_text(s):
    """비교용: 공백과 기호를 지우고 소문자로."""
    return re.sub(r"[\W_]+", "", s, flags=re.UNICODE).lower()


def similar(a, b, threshold):
    na, nb = norm_text(a), norm_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    return difflib.SequenceMatcher(None, na, nb).ratio() >= threshold


# ─────────────────────────────────────────────────────────────
# 1) 영상 준비 (유튜브면 다운로드)
# ─────────────────────────────────────────────────────────────
def download_video(url, log):
    try:
        import yt_dlp
    except ImportError:
        raise RuntimeError("yt-dlp가 설치되어 있지 않습니다.  pip install yt-dlp")

    outdir = tempfile.mkdtemp(prefix="hardsub_")
    log("유튜브 영상 다운로드 중... (소리는 필요 없어서 영상만 받습니다)")
    opts = {
        # 자막을 잘 읽으려면 화질이 중요 → 1080p 이하 중 가장 좋은 영상 트랙
        "format": ("bestvideo[vcodec^=avc1][height<=1080]/"
                   "bestvideo[ext=mp4][height<=1080]/"
                   "bestvideo[height<=1080]/best"),
        "outtmpl": os.path.join(outdir, "video.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = ydl.prepare_filename(info)
    if not os.path.exists(path):  # 확장자가 바뀐 경우 대비
        files = [os.path.join(outdir, f) for f in os.listdir(outdir)]
        if not files:
            raise RuntimeError("다운로드한 파일을 찾을 수 없습니다.")
        path = files[0]
    title = info.get("title") or "youtube_video"
    log(f"다운로드 완료: {title}")
    return path, title


def prepare_input(src, log, cache=None):
    """입력(링크 또는 파일 경로) → (영상 파일 경로, 제목)"""
    src = src.strip().strip('"').strip("'")
    if cache is not None and src in cache:
        return cache[src]
    if is_url(src):
        result = download_video(src, log)
    else:
        if not os.path.isfile(src):
            raise RuntimeError(f"파일을 찾을 수 없습니다: {src}")
        result = (src, os.path.splitext(os.path.basename(src))[0])
    if cache is not None:
        cache[src] = result
    return result


# ─────────────────────────────────────────────────────────────
# 2) 자막 영역 자르기 & OCR
# ─────────────────────────────────────────────────────────────
def region_px(shape, opts):
    h, w = shape[:2]
    y1 = int(h * min(opts.top, opts.bottom) / 100)
    y2 = int(h * max(opts.top, opts.bottom) / 100)
    x1 = int(w * min(opts.left, opts.right) / 100)
    x2 = int(w * max(opts.left, opts.right) / 100)
    y2 = max(y2, y1 + 1)
    x2 = max(x2, x1 + 1)
    return x1, y1, x2, y2


def crop_region(frame, opts):
    x1, y1, x2, y2 = region_px(frame.shape, opts)
    return frame[y1:y2, x1:x2]


class EasyOcrEngine:
    def __init__(self, langs, use_gpu, log):
        try:
            import easyocr
        except ImportError:
            raise RuntimeError("easyocr가 설치되어 있지 않습니다.  pip install easyocr")
        gpu = False
        if use_gpu:
            try:
                import torch
                gpu = torch.cuda.is_available()
            except Exception:
                gpu = False
        model_dir = bundled_model_dir()
        if model_dir:
            log(f"OCR 모델 불러오는 중... ({'GPU' if gpu else 'CPU'} 사용)")
        else:
            log(f"OCR 모델 불러오는 중... ({'GPU' if gpu else 'CPU'} 사용, "
                "처음 실행할 때는 모델 다운로드 때문에 몇 분 걸릴 수 있어요)")
        kwargs = {"gpu": gpu, "verbose": False}
        if model_dir:
            kwargs["model_storage_directory"] = model_dir
        self.reader = easyocr.Reader(langs, **kwargs)

    def read(self, img):
        """[(box, text, conf), ...] 반환"""
        return self.reader.readtext(img)


def ocr_crop(engine, crop, opts):
    import cv2

    h = crop.shape[0]
    scale = 1.0
    if h < 120:  # 너무 작으면 키워서 인식률을 높임
        scale = 120 / max(h, 1)
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    items = []
    for box, text, conf in engine.read(crop):
        text = text.strip()
        if not text or conf < opts.min_conf:
            continue
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        items.append((min(ys), max(ys), min(xs), text))

    # 같은 줄끼리 묶고(세로 위치 기준), 줄 안에서는 왼쪽→오른쪽 순서로
    items.sort(key=lambda b: (b[0] + b[1]) / 2)
    lines = []
    for y1, y2, x, text in items:
        cy, hh = (y1 + y2) / 2, (y2 - y1)
        if lines and abs(cy - lines[-1]["cy"]) < max(hh, lines[-1]["h"]) * 0.5:
            lines[-1]["items"].append((x, text))
        else:
            lines.append({"cy": cy, "h": hh, "items": [(x, text)]})
    result = "\n".join(
        " ".join(t for _, t in sorted(line["items"])) for line in lines
    )
    if len(norm_text(result)) < opts.min_chars:
        return ""
    return result


def changed_ratio(a, b):
    """두 회색조 이미지에서 눈에 띄게 바뀐 픽셀의 비율"""
    import cv2
    import numpy as np
    diff = cv2.absdiff(a, b)
    return float(np.count_nonzero(diff > 40)) / diff.size


# ─────────────────────────────────────────────────────────────
# 3) 영상 훑으면서 자막 수집
# ─────────────────────────────────────────────────────────────
def scan_video(video_path, opts, engine, log, progress=None, stop_event=None):
    import cv2

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError("영상을 열 수 없습니다. 파일 형식을 확인해 주세요.")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if fps <= 0 or fps > 1000:
        fps = 30.0
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    duration = total / fps if total > 0 else 0
    step = max(1, int(round(fps * opts.interval)))
    log(f"영상 길이 약 {fmt_time(duration)}, {opts.interval}초 간격으로 확인합니다.")

    samples = []          # [(시각, 텍스트)]
    last_gray = None
    last_text = ""
    ocr_count = 0
    idx = 0
    while True:
        if stop_event is not None and stop_event.is_set():
            log("사용자가 중지했습니다. 지금까지 읽은 내용으로 저장합니다.")
            break
        if not cap.grab():
            break
        if idx % step == 0:
            ok, frame = cap.retrieve()
            if ok:
                t = idx / fps
                crop = crop_region(frame, opts)
                gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                if last_gray is not None and changed_ratio(gray, last_gray) < opts.change_threshold:
                    text = last_text           # 화면이 거의 그대로 → OCR 생략
                else:
                    text = ocr_crop(engine, crop, opts)
                    ocr_count += 1
                    last_gray, last_text = gray, text
                samples.append((t, text))
                if progress:
                    progress(t, duration)
        idx += 1
    cap.release()
    log(f"화면 {len(samples)}장 확인 (OCR 실행 {ocr_count}회).")
    return samples


# ─────────────────────────────────────────────────────────────
# 4) 같은 자막 합치기
# ─────────────────────────────────────────────────────────────
def merge_samples(samples, opts):
    def best_variant(counter):
        # 가장 많이 읽힌 표기, 동률이면 더 긴 것
        return max(counter.items(), key=lambda kv: (kv[1], len(kv[0])))[0]

    segs = []
    cur = None
    for t, text in samples:
        if not norm_text(text):
            if cur:
                segs.append(cur)
                cur = None
            continue
        if cur and similar(text, cur["text"], opts.similarity):
            cur["end"] = t + opts.interval
            cur["variants"][text] += 1
            cur["text"] = best_variant(cur["variants"])
        else:
            if cur:
                segs.append(cur)
            cur = {"start": t, "end": t + opts.interval,
                   "variants": collections.Counter({text: 1}), "text": text}
    if cur:
        segs.append(cur)

    # OCR이 한두 번 놓쳐서 끊긴 같은 자막을 다시 이어 붙임
    merged = []
    for s in segs:
        if (merged and similar(s["text"], merged[-1]["text"], opts.similarity)
                and s["start"] - merged[-1]["end"] <= opts.interval * 1.01):
            m = merged[-1]
            m["end"] = s["end"]
            m["variants"].update(s["variants"])
            m["text"] = best_variant(m["variants"])
        else:
            merged.append(s)

    return [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in merged]


# ─────────────────────────────────────────────────────────────
# 5) 저장 (docx / srt / txt)
# ─────────────────────────────────────────────────────────────
def write_docx(segments, path, title, source, opts):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    doc = Document()
    for style_name in ("Normal", "Title", "Heading 1"):
        try:
            st = doc.styles[style_name]
        except KeyError:
            continue
        st.font.name = "Malgun Gothic"
        st.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "맑은 고딕")
    doc.styles["Normal"].font.size = Pt(11)

    doc.add_heading(title, level=1)
    info = doc.add_paragraph()
    r = info.add_run(f"출처: {source}\n추출된 자막 {len(segments)}개")
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    for seg in segments:
        p = doc.add_paragraph()
        if opts.timestamps:
            tr = p.add_run(f"[{fmt_time(seg['start'])}]  ")
            tr.bold = True
            tr.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
        lines = seg["text"].split("\n")
        run = p.add_run(lines[0])
        for line in lines[1:]:
            run.add_break()
            run = p.add_run(line)
    doc.save(path)


def write_srt(segments, path):
    with open(path, "w", encoding="utf-8") as f:
        for i, seg in enumerate(segments, 1):
            f.write(f"{i}\n{fmt_time(seg['start'], True)} --> {fmt_time(seg['end'], True)}\n"
                    f"{seg['text']}\n\n")


def write_txt(segments, path, opts):
    with open(path, "w", encoding="utf-8") as f:
        for seg in segments:
            prefix = f"[{fmt_time(seg['start'])}] " if opts.timestamps else ""
            f.write(prefix + seg["text"].replace("\n", " ") + "\n")


# ─────────────────────────────────────────────────────────────
# 전체 실행
# ─────────────────────────────────────────────────────────────
def run(src, opts, log=print, progress=None, stop_event=None, cache=None, engine=None):
    video_path, title = prepare_input(src, log, cache)
    if engine is None:
        engine = EasyOcrEngine(opts.langs, opts.use_gpu, log)
    samples = scan_video(video_path, opts, engine, log, progress, stop_event)
    segments = merge_samples(samples, opts)
    if not segments:
        log("자막을 찾지 못했습니다. '영역 미리보기'로 자막 위치를 확인하고 영역을 조정해 보세요.")
        return []

    out_dir = opts.out_dir or (os.path.dirname(os.path.abspath(src)) if not is_url(src)
                               else default_out_dir())
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, safe_filename(title) + "_자막")
    docx_path = base + ".docx"
    write_docx(segments, docx_path, title, src.strip(), opts)
    saved = [docx_path]
    if opts.save_srt:
        write_srt(segments, base + ".srt")
        saved.append(base + ".srt")
    if opts.save_txt:
        write_txt(segments, base + ".txt", opts)
        saved.append(base + ".txt")
    log(f"자막 {len(segments)}개를 저장했습니다:")
    for p in saved:
        log("  " + p)
    return saved


def grab_preview_frame(video_path, opts, at_sec=None):
    """자막 영역을 빨간 상자로 표시한 미리보기 이미지(PNG 바이트)"""
    import cv2
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError("영상을 열 수 없습니다.")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    if at_sec is None:
        target = int(total * 0.3) if total > 0 else 0
    else:
        target = int(at_sec * fps)
    cap.set(cv2.CAP_PROP_POS_FRAMES, max(target, 0))
    ok, frame = cap.read()
    if not ok:
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        ok, frame = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError("미리보기 화면을 가져오지 못했습니다.")
    x1, y1, x2, y2 = region_px(frame.shape, opts)
    cv2.rectangle(frame, (x1, y1), (x2 - 1, y2 - 1), (0, 0, 255), 3)
    w = frame.shape[1]
    if w > 800:
        frame = cv2.resize(frame, None, fx=800 / w, fy=800 / w, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".png", frame)
    return buf.tobytes()


# ─────────────────────────────────────────────────────────────
# 창 화면 (tkinter)
# ─────────────────────────────────────────────────────────────
def launch_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("하드코딩 자막 추출기")
    root.geometry("720x620")

    q = queue.Queue()
    cache = {}
    state = {"engine": None, "engine_langs": None, "stop": None, "busy": False}

    frm = ttk.Frame(root, padding=12)
    frm.pack(fill="both", expand=True)

    # 입력
    ttk.Label(frm, text="유튜브 링크 또는 영상 파일").grid(row=0, column=0, sticky="w")
    src_var = tk.StringVar()
    ttk.Entry(frm, textvariable=src_var).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(2, 8))

    def pick_file():
        p = filedialog.askopenfilename(filetypes=[("영상 파일", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v"),
                                                  ("모든 파일", "*.*")])
        if p:
            src_var.set(p)
    ttk.Button(frm, text="파일 선택", command=pick_file).grid(row=1, column=3, padx=(6, 0), pady=(2, 8))

    # 자막 영역
    box = ttk.LabelFrame(frm, text="자막 영역 (화면 기준 %, 위=0 · 아래=100)", padding=8)
    box.grid(row=2, column=0, columnspan=4, sticky="ew")
    vars_ = {}
    for i, (key, label, val) in enumerate([("top", "위", 75), ("bottom", "아래", 100),
                                           ("left", "왼쪽", 0), ("right", "오른쪽", 100)]):
        ttk.Label(box, text=label).grid(row=0, column=i * 2, sticky="e", padx=(8 if i else 0, 2))
        v = tk.DoubleVar(value=val)
        ttk.Spinbox(box, from_=0, to=100, increment=1, width=6, textvariable=v).grid(row=0, column=i * 2 + 1)
        vars_[key] = v
    ttk.Label(box, text="미리보기 시각(초, 비우면 자동)").grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
    prev_t = tk.StringVar()
    ttk.Entry(box, textvariable=prev_t, width=8).grid(row=1, column=4, sticky="w", pady=(6, 0))

    # 옵션
    opt = ttk.LabelFrame(frm, text="옵션", padding=8)
    opt.grid(row=3, column=0, columnspan=4, sticky="ew", pady=8)
    ttk.Label(opt, text="확인 간격(초)").grid(row=0, column=0, sticky="w")
    interval_var = tk.DoubleVar(value=0.5)
    ttk.Spinbox(opt, from_=0.1, to=5, increment=0.1, width=6, textvariable=interval_var).grid(row=0, column=1, sticky="w")
    ttk.Label(opt, text="언어(쉼표로 구분)").grid(row=0, column=2, sticky="e", padx=(16, 2))
    langs_var = tk.StringVar(value="ko,en")
    ttk.Entry(opt, textvariable=langs_var, width=12).grid(row=0, column=3, sticky="w")
    ts_var = tk.BooleanVar(value=True)
    srt_var = tk.BooleanVar(value=False)
    txt_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(opt, text="타임스탬프 포함", variable=ts_var).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
    ttk.Checkbutton(opt, text=".srt도 저장", variable=srt_var).grid(row=1, column=2, sticky="w", pady=(6, 0))
    ttk.Checkbutton(opt, text=".txt도 저장", variable=txt_var).grid(row=1, column=3, sticky="w", pady=(6, 0))
    ttk.Label(opt, text="저장 폴더").grid(row=2, column=0, sticky="w", pady=(6, 0))
    out_var = tk.StringVar(value="")
    ttk.Entry(opt, textvariable=out_var).grid(row=2, column=1, columnspan=2, sticky="ew", pady=(6, 0))

    def pick_dir():
        d = filedialog.askdirectory()
        if d:
            out_var.set(d)
    ttk.Button(opt, text="폴더 선택", command=pick_dir).grid(row=2, column=3, sticky="w", padx=(6, 0), pady=(6, 0))
    ttk.Label(opt, text="(비우면 파일은 영상과 같은 폴더, 링크는 다운로드 폴더)", foreground="#666").grid(
        row=3, column=0, columnspan=4, sticky="w")
    opt.columnconfigure(2, weight=1)

    # 버튼
    btns = ttk.Frame(frm)
    btns.grid(row=4, column=0, columnspan=4, sticky="ew")
    preview_btn = ttk.Button(btns, text="영역 미리보기")
    start_btn = ttk.Button(btns, text="추출 시작")
    stop_btn = ttk.Button(btns, text="중지", state="disabled")
    preview_btn.pack(side="left")
    start_btn.pack(side="left", padx=6)
    stop_btn.pack(side="left")

    pbar = ttk.Progressbar(frm, mode="determinate", maximum=100)
    pbar.grid(row=5, column=0, columnspan=4, sticky="ew", pady=8)
    logbox = tk.Text(frm, height=12, wrap="word")
    logbox.grid(row=6, column=0, columnspan=4, sticky="nsew")
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(6, weight=1)

    def collect_opts():
        try:
            o = Options(top=vars_["top"].get(), bottom=vars_["bottom"].get(),
                        left=vars_["left"].get(), right=vars_["right"].get(),
                        interval=max(0.1, interval_var.get()),
                        langs=[s.strip() for s in langs_var.get().split(",") if s.strip()] or ["ko", "en"],
                        timestamps=ts_var.get(), save_srt=srt_var.get(), save_txt=txt_var.get(),
                        out_dir=out_var.get().strip())
        except tk.TclError:
            raise RuntimeError("숫자 입력값을 확인해 주세요.")
        return o

    def log(msg):
        q.put(("log", msg))

    def set_busy(b):
        state["busy"] = b
        preview_btn.config(state="disabled" if b else "normal")
        start_btn.config(state="disabled" if b else "normal")
        stop_btn.config(state="normal" if b else "disabled")

    def do_preview():
        src = src_var.get().strip()
        if not src:
            messagebox.showinfo("안내", "유튜브 링크나 영상 파일을 먼저 넣어 주세요.")
            return
        try:
            o = collect_opts()
            at = float(prev_t.get()) if prev_t.get().strip() else None
        except (RuntimeError, ValueError) as e:
            messagebox.showerror("오류", str(e) or "미리보기 시각을 숫자로 입력해 주세요.")
            return
        set_busy(True)

        def work():
            try:
                path, _ = prepare_input(src, log, cache)
                q.put(("preview", grab_preview_frame(path, o, at)))
            except Exception as e:
                q.put(("error", str(e)))
            q.put(("idle", None))
        threading.Thread(target=work, daemon=True).start()

    def do_start():
        src = src_var.get().strip()
        if not src:
            messagebox.showinfo("안내", "유튜브 링크나 영상 파일을 먼저 넣어 주세요.")
            return
        try:
            o = collect_opts()
        except RuntimeError as e:
            messagebox.showerror("오류", str(e))
            return
        set_busy(True)
        pbar["value"] = 0
        state["stop"] = threading.Event()

        def progress(t, dur):
            if dur > 0:
                q.put(("progress", min(100.0, t / dur * 100)))

        def work():
            try:
                if state["engine"] is None or state["engine_langs"] != o.langs:
                    state["engine"] = EasyOcrEngine(o.langs, o.use_gpu, log)
                    state["engine_langs"] = o.langs
                saved = run(src, o, log, progress, state["stop"], cache, state["engine"])
                q.put(("done", saved))
            except Exception as e:
                q.put(("error", str(e)))
            q.put(("idle", None))
        threading.Thread(target=work, daemon=True).start()

    def do_stop():
        if state["stop"]:
            state["stop"].set()

    preview_btn.config(command=do_preview)
    start_btn.config(command=do_start)
    stop_btn.config(command=do_stop)

    def show_preview(png):
        win = tk.Toplevel(root)
        win.title("자막 영역 미리보기 (빨간 상자 안을 읽습니다)")
        img = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
        lbl = ttk.Label(win, image=img)
        lbl.image = img
        lbl.pack()

    def poll():
        try:
            while True:
                kind, payload = q.get_nowait()
                if kind == "log":
                    logbox.insert("end", payload + "\n")
                    logbox.see("end")
                elif kind == "progress":
                    pbar["value"] = payload
                elif kind == "preview":
                    show_preview(payload)
                elif kind == "error":
                    logbox.insert("end", "오류: " + payload + "\n")
                    logbox.see("end")
                    messagebox.showerror("오류", payload)
                elif kind == "done":
                    pbar["value"] = 100
                    if payload:
                        messagebox.showinfo("완료", "저장했습니다:\n" + "\n".join(payload))
                elif kind == "idle":
                    set_busy(False)
        except queue.Empty:
            pass
        root.after(100, poll)

    log("1) 링크나 파일을 넣고  2) '영역 미리보기'로 빨간 상자가 자막을 감싸는지 확인한 뒤  3) '추출 시작'을 누르세요.")
    poll()
    root.mainloop()


# ─────────────────────────────────────────────────────────────
# 명령줄
# ─────────────────────────────────────────────────────────────
def selftest(log_path="selftest.log"):
    """빌드한 exe가 제대로 묶였는지 확인 (GitHub 자동 빌드에서 사용)"""
    lines = []

    def log(m):
        lines.append(str(m))

    ok = False
    try:
        import cv2
        import numpy as np
        log(f"frozen={FROZEN}, model_dir={bundled_model_dir()}")
        if bundled_model_dir():
            log("models: " + ", ".join(os.listdir(bundled_model_dir())))
        img = np.full((120, 640, 3), 30, np.uint8)
        cv2.putText(img, "HELLO 2026", (30, 85), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 4)
        engine = EasyOcrEngine(["ko", "en"], False, log)
        text = ocr_crop(engine, img, Options())
        log("OCR result: " + repr(text))
        d = tempfile.mkdtemp()
        write_docx([{"start": 0, "end": 1, "text": text or "-"}], os.path.join(d, "t.docx"),
                   "selftest", "selftest", Options())
        log("docx ok")
        import yt_dlp.version
        log("yt-dlp " + yt_dlp.version.__version__)
        import tkinter  # noqa: F401
        log("tkinter ok")
        ok = "HELLO" in text.upper()
    except Exception:
        log(traceback.format_exc())
    log("RESULT: " + ("PASS" if ok else "FAIL"))
    with open(log_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        sys.exit(selftest())
    if len(sys.argv) == 1:
        try:
            launch_gui()
            return
        except ImportError:
            print("창 화면(tkinter)을 쓸 수 없는 환경입니다. 명령줄 사용법은 --help를 보세요.")
            return

    ap = argparse.ArgumentParser(description="영상 화면에 박힌 자막을 추출해 Word 문서로 저장합니다.")
    ap.add_argument("input", help="유튜브 링크 또는 영상 파일 경로")
    ap.add_argument("--top", type=float, default=75, help="자막 영역 위쪽 경계 %% (기본 75)")
    ap.add_argument("--bottom", type=float, default=100, help="자막 영역 아래쪽 경계 %% (기본 100)")
    ap.add_argument("--left", type=float, default=0, help="자막 영역 왼쪽 경계 %% (기본 0)")
    ap.add_argument("--right", type=float, default=100, help="자막 영역 오른쪽 경계 %% (기본 100)")
    ap.add_argument("--interval", type=float, default=0.5, help="확인 간격(초, 기본 0.5)")
    ap.add_argument("--langs", default="ko,en", help="OCR 언어, 쉼표 구분 (기본 ko,en)")
    ap.add_argument("--min-conf", type=float, default=0.3, help="최소 OCR 신뢰도 (기본 0.3)")
    ap.add_argument("--no-timestamps", action="store_true", help="문서에 타임스탬프를 넣지 않음")
    ap.add_argument("--srt", action="store_true", help=".srt 파일도 저장")
    ap.add_argument("--txt", action="store_true", help=".txt 파일도 저장")
    ap.add_argument("--cpu", action="store_true", help="GPU가 있어도 CPU만 사용")
    ap.add_argument("--out-dir", default="", help="저장 폴더")
    ap.add_argument("--preview", action="store_true",
                    help="추출 대신 자막 영역 미리보기 이미지(region_preview.png)만 저장")
    a = ap.parse_args()

    opts = Options(top=a.top, bottom=a.bottom, left=a.left, right=a.right,
                   interval=max(0.1, a.interval),
                   langs=[s.strip() for s in a.langs.split(",") if s.strip()],
                   min_conf=a.min_conf, timestamps=not a.no_timestamps,
                   save_srt=a.srt, save_txt=a.txt, use_gpu=not a.cpu, out_dir=a.out_dir)
    try:
        if a.preview:
            path, _ = prepare_input(a.input, print)
            out = os.path.join(opts.out_dir or os.getcwd(), "region_preview.png")
            with open(out, "wb") as f:
                f.write(grab_preview_frame(path, opts))
            print("미리보기 저장:", out)
        else:
            run(a.input, opts)
    except RuntimeError as e:
        print("오류:", e)
        sys.exit(1)


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
