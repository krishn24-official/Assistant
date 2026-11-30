"""
Run a local language model on this PC so commands keep working without internet.

    python tools/local_llm.py                 # start (GPU via Vulkan if available, else CPU)
    python tools/local_llm.py --cpu           # force CPU
    python tools/local_llm.py --model local_models/<file>.gguf

Uses llama.cpp's llama-server (portable, no install) from local_models/llama-vulkan
or local_models/llama-cpu, serving an OpenAI-compatible API on port 8090. The brain
tries it automatically when the cloud providers fail (provider "local").
"""
import argparse
import glob
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "local_models")
PORT = 8090


def find_model(preferred=None):
    if preferred:
        return preferred
    found = sorted(glob.glob(os.path.join(MODELS, "*.gguf")), key=os.path.getsize)
    if not found:
        sys.exit(f"No .gguf model in {MODELS}. Download one first (see README).")
    return found[0]                      # smallest first: fits in 8 GB RAM alongside Whisper


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--cpu", action="store_true", help="don't use the GPU")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--ctx", type=int, default=4096)
    args = ap.parse_args()

    gpu_build = os.path.join(MODELS, "llama-vulkan", "llama-server.exe")
    cpu_build = os.path.join(MODELS, "llama-cpu", "llama-server.exe")
    use_gpu = not args.cpu and os.path.exists(gpu_build)
    server = gpu_build if use_gpu else cpu_build
    if not os.path.exists(server):
        sys.exit(f"llama-server.exe not found in {MODELS}/llama-vulkan or llama-cpu.")

    model = find_model(args.model)
    cmd = [server, "-m", model, "--host", "127.0.0.1", "--port", str(args.port),
           "-c", str(args.ctx), "--jinja",          # --jinja: model's own chat template, needed for tool calls
           "-ngl", "99" if use_gpu else "0",
           "--threads", str(max(1, (os.cpu_count() or 4) // 2))]
    print(f"Starting local model {os.path.basename(model)} on {'GPU (Vulkan)' if use_gpu else 'CPU'} "
          f"at http://127.0.0.1:{args.port} ... (Ctrl+C to stop)")
    try:
        subprocess.run(cmd, check=False)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
