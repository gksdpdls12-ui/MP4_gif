import os
import subprocess
import tempfile
from pathlib import Path

import cv2
import streamlit as st

st.set_page_config(page_title="MP4 → GIF 변환기", page_icon="🎬", layout="centered")
st.title("🎬 MP4 → GIF 변환기")


# ── FFmpeg 감지 ────────────────────────────────────────────────────────────────
@st.cache_resource
def _find_ffmpeg():
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except ImportError:
        pass
    import shutil
    return shutil.which("ffmpeg")

FFMPEG = _find_ffmpeg()

if not FFMPEG:
    st.error(
        "FFmpeg를 찾을 수 없습니다.\n\n"
        "터미널에서 아래 명령어를 실행하세요:\n```\npip install imageio-ffmpeg\n```"
    )
    st.stop()


# ── 유틸리티 ──────────────────────────────────────────────────────────────────
def fmt_size(b: int) -> str:
    return f"{b / 1_048_576:.2f} MB" if b >= 1_048_576 else f"{b / 1024:.0f} KB"


def video_info(path: str) -> dict | None:
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        return None
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    info = {
        "width":    int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
        "height":   int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
        "fps":      fps,
        "duration": total / fps if fps > 0 else 0,
    }
    cap.release()
    return info


def gif_convert(src, dst, fps, width, ss=0.0, dur=None) -> tuple[bool, str]:
    """FFmpeg 2-패스 팔레트 GIF 변환 (최고 품질)."""
    pal = dst + ".pal.png"

    def base(with_pal=False):
        a = [FFMPEG, "-y"]
        if ss > 0:
            a += ["-ss", str(ss)]
        a += ["-i", src]
        if dur:
            a += ["-t", str(dur)]
        if with_pal:
            a += ["-i", pal]
        return a

    sf = f"fps={fps},scale={width}:-1:flags=lanczos"

    # 1패스: 팔레트 생성
    r1 = subprocess.run(
        base() + ["-vf", f"{sf},palettegen=stats_mode=diff", pal],
        capture_output=True, text=True,
    )
    if r1.returncode != 0:
        return False, r1.stderr[-1500:]

    # 2패스: 팔레트 적용 + 디더링
    r2 = subprocess.run(
        base(True) + [
            "-filter_complex",
            f"[0:v]{sf}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle",
            dst,
        ],
        capture_output=True, text=True,
    )
    try:
        os.remove(pal)
    except OSError:
        pass

    return (True, "") if r2.returncode == 0 else (False, r2.stderr[-1500:])


def gif_fit_size(src, dst, fps, target_mb, ss, dur, max_w, cb) -> tuple[bool, str]:
    """이진 탐색으로 목표 용량에 맞는 최대 해상도를 찾습니다."""
    target = int(target_mb * 1_048_576)
    lo, hi = 160, max_w

    def try_w(w, p0, label):
        cb(p0, label)
        return gif_convert(src, dst, fps, w, ss, dur)

    ok, err = try_w(hi, 0.05, f"최고 품질 시도… ({hi}px)")
    if not ok:
        return False, err
    if os.path.getsize(dst) <= target:
        return True, ""

    best = lo
    for i in range(6):
        mid = (lo + hi) // 2
        if mid in (lo, hi):
            break
        ok, err = try_w(mid, 0.15 + i * 0.12, f"최적 크기 탐색… ({mid}px)")
        if not ok:
            return False, err
        if os.path.getsize(dst) <= target:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1

    return try_w(best, 0.88, f"최종 변환… ({best}px)")


# ── 프리셋 (해상도는 항상 원본 유지, FPS만 다름) ─────────────────────────────
PRESETS = {
    "소  — 8fps  (용량 작음)":   dict(fps=8),
    "중  — 15fps (균형)":        dict(fps=15),
    "고  — 24fps (부드러운 동작)": dict(fps=24),
}

# ── 세션 상태 초기화 ──────────────────────────────────────────────────────────
for k, v in [("result_bytes", None), ("result_name", ""), ("result_size", 0),
             ("result_dims", ""), ("src_path", ""), ("up_key", None)]:
    if k not in st.session_state:
        st.session_state[k] = v

# ── 파일 업로드 ───────────────────────────────────────────────────────────────
up = st.file_uploader("MP4 파일 업로드", type=["mp4", "mov", "avi", "mkv"])
if not up:
    st.caption("MP4, MOV, AVI, MKV 지원")
    st.stop()

up_key = (up.name, up.size)
if st.session_state.up_key != up_key or not os.path.exists(st.session_state.src_path):
    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(up.name).suffix) as f:
        f.write(up.read())
        st.session_state.src_path = f.name
        st.session_state.up_key = up_key
        st.session_state.result_bytes = None

src_path = st.session_state.src_path
info = video_info(src_path)

if info:
    c1, c2, c3 = st.columns(3)
    c1.metric("해상도", f"{info['width']} × {info['height']} px")
    c2.metric("재생 시간", f"{info['duration']:.1f}초")
    c3.metric("원본 크기", fmt_size(os.path.getsize(src_path)))
    orig_w, orig_h, total_dur = info["width"], info["height"], info["duration"]
else:
    orig_w, orig_h, total_dur = 640, 360, 0.0

st.divider()

# ── 구간 설정 ─────────────────────────────────────────────────────────────────
ss, clip_dur = 0.0, None
with st.expander("✂️ 구간 설정 (선택사항)"):
    if st.checkbox("특정 구간만 변환") and total_dur > 0:
        a, b = st.columns(2)
        ss  = a.number_input("시작 (초)", 0.0, float(max(1, total_dur - 1)), 0.0, 0.5)
        end = b.number_input("종료 (초)", ss + 0.5, total_dur, min(total_dur, ss + 10.0), 0.5)
        clip_dur = round(end - ss, 2)
        st.caption(f"선택 구간: **{clip_dur:.1f}초**")

# ── 변환 모드 ─────────────────────────────────────────────────────────────────
mode = st.radio("변환 모드", ["프리셋", "직접 설정"], horizontal=True)

fps, width, target_mb = 15, orig_w, None

if mode == "프리셋":
    preset_name = st.selectbox("프리셋 선택", list(PRESETS))
    fps = PRESETS[preset_name]["fps"]
    width = orig_w          # 항상 원본 해상도
    st.caption(f"출력 해상도 **{orig_w} × {orig_h} px** (원본)  |  FPS {fps}")
else:
    c1, c2 = st.columns(2)
    fps   = c1.slider("FPS (초당 프레임)", 5, 30, 15)
    width = c2.slider("가로 크기 (px)", 240, max(orig_w, 240), orig_w, 40)
    out_h = int(width * orig_h / orig_w)
    st.caption(f"출력 해상도 **{width} × {out_h} px**")
    if st.checkbox("목표 용량 지정"):
        target_mb = st.number_input("목표 용량 (MB)", 0.5, 200.0, 5.0, 0.5)
        st.caption("⏳ 목표 용량 지정 시 여러 번 변환하므로 다소 시간이 걸립니다.")

# ── 파일명 ────────────────────────────────────────────────────────────────────
out_name = st.text_input("저장 파일명 (.gif)", Path(up.name).stem)
st.divider()

# ── 변환 실행 ─────────────────────────────────────────────────────────────────
if st.button("🚀 GIF 변환 시작", type="primary", use_container_width=True):
    st.session_state.result_bytes = None
    dst_path = os.path.join(tempfile.gettempdir(), f"{out_name}.gif")
    bar = st.progress(0.0)
    msg = st.empty()

    def update(pct: float, txt: str = "변환 중…"):
        bar.progress(min(float(pct), 1.0))
        msg.caption(txt)

    try:
        if target_mb:
            ok, err = gif_fit_size(
                src_path, dst_path, fps, target_mb, ss, clip_dur,
                min(orig_w, width), update,
            )
        else:
            update(0.1, "팔레트 생성 중…")
            ok, err = gif_convert(src_path, dst_path, fps, width, ss, clip_dur)

        bar.progress(1.0)

        if ok and os.path.exists(dst_path):
            with open(dst_path, "rb") as fh:
                st.session_state.result_bytes = fh.read()
            st.session_state.result_name = f"{out_name}.gif"
            st.session_state.result_size = len(st.session_state.result_bytes)
            out_h_result = int(width * orig_h / orig_w)
            st.session_state.result_dims = f"{width} × {out_h_result}"
            msg.success(f"✅ 변환 완료!")
        else:
            bar.empty()
            msg.error(f"❌ 변환 실패\n```\n{err}\n```")

    except Exception as exc:
        bar.empty()
        msg.error(f"오류 발생: {exc}")
    finally:
        try:
            os.remove(dst_path)
        except OSError:
            pass

# ── 결과 표시 ─────────────────────────────────────────────────────────────────
if st.session_state.result_bytes:
    name = st.session_state.result_name
    size = st.session_state.result_size
    dims = st.session_state.result_dims
    data = st.session_state.result_bytes

    c1, c2 = st.columns(2)
    c1.metric("출력 해상도", f"{dims} px")
    c2.metric("파일 크기", fmt_size(size))

    st.download_button(
        f"⬇️ {name} 다운로드",
        data, name, "image/gif",
        use_container_width=True,
    )
    if size < 15 * 1_048_576:
        st.image(data, caption=name)
    else:
        st.info("파일이 15MB를 초과하여 미리보기는 생략합니다.")
