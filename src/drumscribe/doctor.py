"""Environment check: can this machine run drumscribe, and on which device.

    python -m drumscribe.doctor [--gpu-test]

Prints one line per check (OK / 注意 / 缺少) with how to fix it; exits 1 when something required is missing. It only
reads: nothing is downloaded, installed or written (the library folder is tested for write access with a temporary
file that is removed again). --gpu-test also runs a few seconds of tensor work on the chosen device.
"""

import argparse
import importlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

OK, WARN, FAIL = "OK", "注意", "缺少"
_MARK = {OK: "✓", WARN: "!", FAIL: "✗"}
DARWIN = sys.platform == "darwin"

# sha256 of the Beat This! checkpoints the project has used (downloaded from the official server / the author's mirror)
BEAT_THIS_SHA256 = {
    "final0": "8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331",
    "final2": "8f810c0a44d3a979b0372b00fa61b4e3f83a8f2a6d963c7791b9d4852cdd1abc",
}

results: list[tuple[str, str, str, str]] = []


def report(state: str, name: str, detail: str = "", fix: str = "") -> None:
    results.append((state, name, detail, fix))
    print(f"[{_MARK[state]}] {name}" + (f"：{detail}" if detail else ""), flush=True)
    if fix and state != OK:
        for line in fix.splitlines():
            print(f"      → {line}", flush=True)


def section(title: str) -> None:
    print(f"\n== {title} ==", flush=True)


def _apt(pkg: str) -> str:
    return f"brew install {pkg}" if DARWIN else f"sudo apt install {pkg}"


def _wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def _version(cmd: list[str]) -> str | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (r.stdout or r.stderr).strip()
    return out.splitlines()[0] if out else ""


def _num(s: str) -> tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", s or "")
    return tuple(int(x) for x in m.groups() if x is not None) if m else ()


# ------------------------------------------------------------------ checks


def check_system() -> None:
    section("系统")
    wsl = _wsl()
    report(OK, "系统", f"{platform.system()} {platform.release()} {platform.machine()}" + ("（WSL2）" if wsl else ""))
    v = sys.version_info
    if v < (3, 11):
        report(FAIL, "Python", platform.python_version(), "需要 3.11 以上：在项目目录 `uv sync`（uv 会自己下载 Python 3.11）")
    else:
        report(OK, "Python", f"{platform.python_version()}（{sys.executable}）")
    enc = sys.getfilesystemencoding()
    if enc.lower().replace("-", "") != "utf8":
        report(WARN, "文件名编码", enc, "歌名里有日文 / 中文时会出错：export LANG=C.UTF-8（或 en_US.UTF-8）")


def check_torch() -> bool:
    section("PyTorch 和 GPU")
    try:
        import torch
    except Exception as e:
        report(FAIL, "torch", f"无法 import：{e}", "在项目目录运行 `uv sync`")
        return False
    cuda_build = torch.version.cuda
    report(OK, "torch", f"{torch.__version__}" + (f"（CUDA {cuda_build} 版）" if cuda_build else "（没有 CUDA）"))
    if platform.system() == "Linux" and platform.machine() == "x86_64" and not cuda_build:
        report(WARN, "torch 的 CUDA 支持", "装的是只有 CPU 的 torch",
               "uv.lock 在 Linux x86_64 上锁的是带 CUDA 12.8 的 torch：`uv sync` 重新安装，不要手动 pip install torch")
    if torch.cuda.is_available():
        n = torch.cuda.device_count()
        for i in range(n):
            p = torch.cuda.get_device_properties(i)
            cap = f"sm_{p.major}{p.minor}"
            report(OK, f"GPU {i}", f"{p.name}，显存 {p.total_memory / 2**30:.1f} GB，计算能力 {p.major}.{p.minor}")
            archs = torch.cuda.get_arch_list()
            if archs and cap not in archs and not any(a.startswith("compute_") and int(a[8:]) <= p.major * 10 + p.minor
                                                      for a in archs):
                report(FAIL, f"GPU {i} 与 torch", f"这个 torch 没有为 {cap} 编译（支持 {' '.join(archs)}）",
                       "换一个支持这块显卡的 torch 版本；临时可用 DRUMSCRIBE_DEVICE=cpu")
            if p.total_memory < 6 * 2**30:
                report(WARN, f"GPU {i} 显存", f"{p.total_memory / 2**30:.1f} GB",
                       "BS-RoFormer 分轨可能显存不够（CUDA out of memory）：改用 HTDemucs，或 DRUMSCRIBE_DEVICE=cpu")
        try:
            drv = _version(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"])
            if drv:
                report(OK, "NVIDIA 驱动", drv)
        except Exception:
            pass
    elif cuda_build:
        fix = ("WSL2：GPU 驱动装在 Windows 侧（普通的 NVIDIA 游戏 / Studio 驱动即可），WSL 里不要装 Linux 驱动；"
               "`nvidia-smi` 在 WSL 里应能看到显卡，看不到时在 Windows 里 `wsl --update`") if _wsl() else \
              "装 NVIDIA 驱动（Ubuntu：sudo ubuntu-drivers install，然后重启），`nvidia-smi` 能看到显卡后再试"
        smi = _version(["nvidia-smi", "-L"])
        report(WARN, "CUDA", "torch 看不到 GPU" + (f"（nvidia-smi：{smi}）" if smi else "（找不到 nvidia-smi）"), fix)
    if torch.backends.mps.is_available():
        report(OK, "Apple GPU（MPS）", "可用")
    return True


def check_device(gpu_test: bool) -> None:
    from .core import device as dv

    req = dv.requested()
    raw = os.environ.get("DRUMSCRIBE_DEVICE")
    if raw and raw.strip().lower() not in dv.CHOICES:
        report(WARN, "DRUMSCRIBE_DEVICE", f"{raw!r} 不认识，按 auto", f"可选：{' / '.join(dv.CHOICES)}")
    sep, light = dv.device(), dv.light_device()
    report(OK if sep != "cpu" or req == "cpu" else WARN, "会用的设备",
           f"分轨 / 鼓内分离：{sep}；节拍 / 鼓谱识别：{light}（DRUMSCRIBE_DEVICE={req}）",
           "" if sep != "cpu" else "只用 CPU：能用，但分轨和鼓内分离会慢几倍（M3 上鼓内分离 CPU 比 MPS 慢约 4 倍）")
    if gpu_test and sep != "cpu":
        import torch

        try:
            torch.set_grad_enabled(False)
            t = time.time()
            x = torch.randn(2048, 2048, device=sep)
            for _ in range(20):
                x = torch.tanh(x @ x / 2048)
            conv = torch.nn.Conv1d(2, 64, 1024, stride=256).to(sep)
            y = conv(torch.randn(1, 2, 44100 * 10, device=sep))
            float(x.sum()), float(y.sum())
            report(OK, "GPU 计算测试", f"{sep}，{time.time() - t:.1f} 秒")
        except Exception as e:
            report(FAIL, "GPU 计算测试", f"{type(e).__name__}: {str(e)[:200]}",
                   "把这段输出贴给开发者；临时可用 DRUMSCRIBE_DEVICE=cpu")


def check_packages() -> None:
    section("Python 包")
    for mod, what in [("audio_separator.separator", "audio-separator（BS-RoFormer、DrumSep）"), ("demucs", "demucs（HTDemucs）"),
                      ("beat_this.inference", "Beat This!"), ("adtof_pytorch", "ADTOF"), ("sklearn", "scikit-learn"),
                      ("onnxruntime", "onnxruntime"), ("fastapi", "fastapi"), ("soundfile", "soundfile")]:
        try:
            m = importlib.import_module(mod)
            from importlib.metadata import version

            dist = {"audio_separator.separator": "audio-separator", "beat_this.inference": "beat-this",
                    "adtof_pytorch": "adtof-pytorch", "sklearn": "scikit-learn"}.get(mod, mod)
            try:
                v = version(dist)
            except Exception:
                v = getattr(m, "__version__", "")
            report(OK, what, v)
        except Exception as e:
            fix = "`uv sync`"
            if mod == "soundfile":
                fix += "；Linux 上若报 libsndfile：sudo apt install libsndfile1"
            report(FAIL, what, f"无法 import：{type(e).__name__}: {str(e)[:160]}", fix)
    try:
        from adtof_pytorch import get_default_weights_path

        p = get_default_weights_path()
        if not p or not Path(p).exists():
            report(FAIL, "ADTOF 权重", str(p), "随包安装的权重不见了：`uv sync --reinstall-package adtof-pytorch`")
    except Exception:
        pass


def check_models() -> None:
    section("模型权重")
    from .core.steps import STEPS

    cache = Path.home() / ".cache"
    mac = "从 Mac 拷：rsync -a <mac>:.cache/{} ~/.cache/{}"
    for step in STEPS.values():
        for a in step.algos.values():
            for c in a.cached:
                p = cache / c
                name = f"{step.name} · {a.name}" + ("（默认）" if a.id == step.default else "")
                if p.exists():
                    detail = str(p)
                    m = re.match(r"beat_this-(\w+)\.ckpt", p.name)
                    if m and m.group(1) in BEAT_THIS_SHA256 and p.stat().st_size > 0:
                        import hashlib

                        h = hashlib.sha256(p.read_bytes()).hexdigest()
                        if h != BEAT_THIS_SHA256[m.group(1)]:
                            report(WARN, name, f"{p}：校验和和项目用的不同（{h[:12]}…）", "文件可能下载不完整：重新下载或从 Mac 拷")
                            continue
                    report(OK, name, detail)
                    continue
                default = a.id == step.default
                if c.startswith("torch/hub"):
                    fix = (mac.format("torch/hub/checkpoints/", "torch/hub/checkpoints/") +
                           f"\n或从作者的镜像下载（官方服务器 503，见 https://github.com/CPJKU/beat_this/issues/20），"
                           f"保存为 {p}")
                elif c.startswith("audio-separator"):
                    fix = mac.format("audio-separator/", "audio-separator/") + "\n不拷的话第一次分轨时会自动下载（需联网）"
                else:
                    fix = "第一次使用时自动下载（需联网）；或从 Mac 拷 ~/.cache/huggingface/hub/ 里对应的文件夹"
                report(FAIL if default and c.startswith("torch/hub") else WARN, name, f"不在本机（{p}）", fix)
    from .parts.drums.timbre.fine import MODEL_PATH

    if MODEL_PATH.exists():
        try:
            import joblib

            joblib.load(MODEL_PATH)
            report(OK, "细分模型", str(MODEL_PATH))
        except Exception as e:
            report(FAIL, "细分模型", f"{MODEL_PATH} 读不出来：{type(e).__name__}: {str(e)[:160]}",
                   "scikit-learn 版本和训练时不同？用 `uv sync` 装 uv.lock 里的版本")
    else:
        report(WARN, "细分模型", f"不在 {MODEL_PATH}",
               "它在 git 里（data/cymbal_clf.joblib）：`git checkout -- data/cymbal_clf.joblib`，或从 Mac 拷；\n"
               "没有它也能用，但鼓谱只有粗分类（没有开 / 闭镲、ride / crash、嗵鼓高低）")


def check_tools() -> None:
    section("外部命令")
    for cmd in ("ffmpeg", "ffprobe"):
        if shutil.which(cmd):
            report(OK, cmd, _version([cmd, "-version"]) or "")
        else:
            report(FAIL, cmd, "找不到（导入歌曲、分轨、变速都要用）", _apt("ffmpeg"))
    if shutil.which("rubberband"):
        v = _version(["rubberband", "--version"]) or ""
        if _num(v) and _num(v) < (3,):
            report(FAIL, "rubberband", f"版本 {v}：变速用的 -3（R3 引擎）要 3.0 以上",
                   "Ubuntu 24.04 / Debian 12 的 rubberband-cli 是 3.x；22.04 的是 2.0，要换新系统或自己编译 Rubber Band 3")
        else:
            report(OK, "rubberband", v)
    else:
        report(FAIL, "rubberband", "找不到（练习时变速要用）", "brew install rubberband" if DARWIN else "sudo apt install rubberband-cli")
    if shutil.which("lilypond"):
        v = _version(["lilypond", "--version"]) or ""
        if _num(v) and _num(v) < (2, 24):
            report(WARN, "lilypond", f"{v}：谱子按 2.24 写，旧版可能排版出错", "装 LilyPond 2.24 以上（Ubuntu 24.04 的 apt 版即可）")
        else:
            report(OK, "lilypond", v)
    else:
        report(WARN, "lilypond", "找不到（只影响 PDF 导出；MIDI / MusicXML 照常）", _apt("lilypond"))


def check_library() -> None:
    section("曲目库")
    from .core import paths

    lib = paths.WORK
    where = f"{lib}（来自 {paths.WORK_FROM}）"
    if not lib.exists():
        if lib.parent.exists():
            report(OK, "曲目库", f"{where}：还不存在，启动服务时会建")
        else:
            report(FAIL, "曲目库", f"{where}：上一级文件夹也不存在", "换个位置：python -m drumscribe.ui --library <文件夹>")
        target = lib.parent if lib.parent.exists() else None
    elif not lib.is_dir():
        report(FAIL, "曲目库", f"{where}：不是文件夹", "python -m drumscribe.ui --library <文件夹>")
        target = None
    else:
        n = sum(1 for p in lib.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
        target = lib
        try:
            with tempfile.NamedTemporaryFile(dir=lib, prefix=".doctor-"):
                pass
            report(OK, "曲目库", f"{where}，{n} 首歌，可写")
        except OSError as e:
            report(FAIL, "曲目库", f"{where}：不能写入（{e}）", "改权限，或 --library 换个位置")
    if target is not None:
        free = shutil.disk_usage(target).free / 1e9
        report(OK if free >= 5 else WARN, "剩余空间", f"{free:.0f} GB", "" if free >= 5 else "每首歌的分轨约 300 MB，空间不够时导入会被拒绝")
        if _wsl() and str(lib).startswith("/mnt/"):
            report(WARN, "曲目库在 Windows 磁盘上", str(lib),
                   "WSL 访问 /mnt/c 很慢、文件锁不可靠：放到 Linux 这边，例如 --library ~/drumscribe-library")


def main() -> None:
    import warnings

    warnings.filterwarnings("ignore")  # deprecation noise of the model libraries on import
    ap = argparse.ArgumentParser(prog="python -m drumscribe.doctor", description="检查这台机器能不能跑 drumscribe")
    ap.add_argument("--gpu-test", action="store_true", help="在 GPU 上跑几秒计算，确认真的能用")
    args = ap.parse_args()
    print("drumscribe 环境自检", flush=True)
    check_system()
    if check_torch():
        check_device(args.gpu_test)
        check_packages()
        check_models()
    check_tools()
    check_library()
    fails = [r for r in results if r[0] == FAIL]
    warns = [r for r in results if r[0] == WARN]
    print(f"\n结果：{len(fails)} 项缺少，{len(warns)} 项注意" + ("" if fails else "；可以启动：python -m drumscribe.ui"), flush=True)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
