"""
Run a local language model on this PC so commands keep working without internet.

    python tools/local_llm.py                 # GPU if it has room, otherwise CPU
    python tools/local_llm.py --cpu           # force CPU
    python tools/local_llm.py --model local_models/<file>.gguf

Uses llama.cpp's llama-server (portable, no install) from local_models/llama-vulkan
or local_models/llama-cpu, serving an OpenAI-compatible API on port 8090. The brain
tries it automatically when the cloud providers fail (provider "local").

GPU choice: only the single best dedicated GPU is used (not the Intel/integrated
chip, which borrows system RAM), and only if it has enough free memory. If loading
on the GPU still fails (e.g. another app grabbed GPU memory), it restarts on the CPU.
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "local_models")
PORT = 8090
GPU_BUILD = os.path.join(MODELS, "llama-vulkan", "llama-server.exe")
CPU_BUILD = os.path.join(MODELS, "llama-cpu", "llama-server.exe")
HEADROOM_MB = 600            # context cache + scratch space on top of the model file
LOAD_TIMEOUT_S = 120
INTEGRATED = ("intel", "uhd", "iris", "llvmpipe", "microsoft basic")


def find_model(preferred=None):
    if preferred:
        return preferred
    found = sorted(glob.glob(os.path.join(MODELS, "*.gguf")), key=os.path.getsize)
    if not found:
        sys.exit(f"No .gguf model in {MODELS}. Download one first (see README).")
    return found[0]                      # smallest first: fits in 8 GB RAM alongside Whisper


def best_gpu(model_mb: float):
    """('Vulkan1', 'NVIDIA GeForce GTX 1650', free_mb) for the dedicated GPU with the most
    free memory, if it can hold the model; otherwise None."""
    if not os.path.exists(GPU_BUILD):
        return None
    try:
        out = subprocess.run([GPU_BUILD, "--list-devices"], capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return None
    devices = []
    for m in re.finditer(r"^\s*(Vulkan\d+): (.+?) \(\d+ MiB, (\d+) MiB free\)", out, re.M):
        dev, name, free = m.group(1), m.group(2), int(m.group(3))
        if not any(word in name.lower() for word in INTEGRATED):
            devices.append((dev, name, free))
    if not devices:
        return None
    dev = max(devices, key=lambda d: d[2])
    return dev if dev[2] >= model_mb + HEADROOM_MB else None


def start(server, model, port, ctx, device=None):
    cmd = [server, "-m", model, "--host", "127.0.0.1", "--port", str(port), "-c", str(ctx),
           "--jinja",                                   # model's own chat template: needed for tool calls
           "--threads", str(max(1, (os.cpu_count() or 4) // 2))]
    cmd += ["--device", device, "-ngl", "99"] if device else ["-ngl", "0"]
    return subprocess.Popen(cmd)


def wait_until_ready(proc, port) -> bool:
    """True once the server answers /health; False if it exits while loading."""
    deadline = time.time() + LOAD_TIMEOUT_S
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1)
    proc.terminate()
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--cpu", action="store_true", help="don't use the GPU")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--ctx", type=int, default=4096)
    args = ap.parse_args()

    model = find_model(args.model)
    model_mb = os.path.getsize(model) / 2**20
    gpu = None if args.cpu else best_gpu(model_mb)

    plans = []
    if gpu:
        plans.append((GPU_BUILD, gpu[0], f"GPU {gpu[1]} ({gpu[2]} MB free)"))
    elif not args.cpu:
        print(f"No dedicated GPU with {model_mb + HEADROOM_MB:.0f} MB free - using the CPU.")
    plans.append((CPU_BUILD if os.path.exists(CPU_BUILD) else GPU_BUILD, None, "CPU"))

    for server, device, where in plans:
        print(f"Starting {os.path.basename(model)} on {where} at http://127.0.0.1:{args.port} ...")
        proc = start(server, model, args.port, args.ctx, device)
        if wait_until_ready(proc, args.port):
            print(f"\nReady on {where}. The brain will use it when the cloud is unreachable. Ctrl+C to stop.")
            try:
                proc.wait()
            except KeyboardInterrupt:
                proc.terminate()
            return
        print(f"\nCould not load the model on {where}." + (" Trying the CPU instead..." if device else ""))
    sys.exit("The local model could not be started. See the messages above.")


if __name__ == "__main__":
    main()
