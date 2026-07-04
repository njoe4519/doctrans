"""GPU-only inference service for DocTranslate, deployed on Modal.

This module intentionally does NOT run the babeldoc PDF pipeline (parsing,
paragraph building, typesetting, rendering -- all CPU-bound, no GPU needed).
That work stays on the user's own machine. This deploys two GPU-backed HTTP
endpoints -- a vLLM OpenAI-compatible chat server and a MinerU layout-parse
endpoint -- so Modal is only billed for actual GPU inference time, not for
CPU/RAM spent parsing and rendering PDFs.

Deploy once with:
    modal deploy backend/doctranslate/modal_runner.py

The deploy output prints the two endpoint URLs. Put them (plus the
GPU_AUTH_TOKEN secret value below) into the app's Settings, or pass them to
`doctranslate translate --ollama-url <vllm-url>/v1 --api-key <token>
--mineru-api <mineru-url>/parse`.

Requires a Modal secret providing the shared bearer token both endpoints
check, created once with:
    modal secret create doctranslate-gpu-auth GPU_AUTH_TOKEN=<pick-a-random-value>
"""

import os
import sys
import time
import tempfile
import subprocess
import modal

app = modal.App("doctranslate-cloud")
volume = modal.Volume.from_name("hf-cache-vol", create_if_missing=True)

image = (
    modal.Image.debian_slim(python_version="3.10")
    .apt_install("git", "libgl1", "libglib2.0-0")
    .pip_install("vllm>=0.19.0")
    .pip_install("mineru[all]>=3.0.4")
    .pip_install(
        "openai>=1.59.3",
        "pymupdf>=1.25.1",
        "pypdf>=5.0.0",
        "scipy>=1.15.3",
        "uharfbuzz>=0.50.2",
        "python-docx>=1.1.2",
        "python-pptx>=1.0.2",
        "ebooklib>=0.18",
        "beautifulsoup4>=4.12.3",
        "lxml>=5.2.2",
        "tiktoken>=0.9.0",
        "Levenshtein>=0.27.1",
        "opencv-python-headless>=4.10.0.84",
        "bitstring>=4.3.0",
        "configargparse>=1.7",
        "peewee>=3.17.8",
        "xsdata[cli,lxml,soap]>=24.12",
        "msgpack>=1.1.0",
        "tenacity>=9.0.0",
        "scikit-image>=0.25.2",
        "freetype-py>=2.5.1",
        "pyzstd>=0.17.0",
        "rtree>=1.4.0",
        "chardet>=5.2.0",
        "scikit-learn>=1.7.1",
        "hyperscan>=0.7.13",
        "python-multipart>=0.0.9",
    )
    .run_commands(
        "mineru-models-download --source huggingface --model_type all"
    )
    .pip_install("onnx", "onnxruntime")
)

# Newer, stronger-on-Vietnamese generation than Qwen3-14B (see FLORES-200 comparison).
# MoE: 35B total / 3B active params, so per-token compute stays cheap even though the
# full weights (~20GB in AWQ/GPTQ) must be resident in VRAM.
DEFAULT_MODEL = "Qwen/Qwen3.6-35B-A3B"
# 80GB card so the resident model (~20GB) leaves headroom for vLLM continuous batching
# to serve several files' worth of requests concurrently on the SAME warm GPU.
DEFAULT_GPU = "A100-80GB"
# Max concurrent requests a single warm container will accept across both endpoints.
MAX_CONCURRENT = 6
AUTH_SECRET_NAME = "doctranslate-gpu-auth"  # provides GPU_AUTH_TOKEN, see module docstring


@app.cls(
    image=image,
    secrets=[
        modal.Secret.from_name("huggingface-secret"),
        modal.Secret.from_name(AUTH_SECRET_NAME),
    ],
    volumes={"/root/hf_cache": volume},
    gpu=DEFAULT_GPU,
    timeout=2400,
    scaledown_window=120,  # stay warm briefly so a burst of local requests reuses the GPU
)
@modal.concurrent(max_inputs=MAX_CONCURRENT)
class GPUInferenceService:
    """One warm GPU container backing both the vLLM chat endpoint and the MinerU
    layout-parse endpoint, so both share the one billed GPU instead of each needing
    its own.
    """

    model_name: str = modal.parameter(default=DEFAULT_MODEL)

    @modal.enter()
    def start_vllm(self):
        os.environ["HF_HOME"] = "/root/hf_cache"
        # Persist Triton's compiled-kernel cache on the same volume as the HF weights,
        # so the GDN/MoE kernel JIT-compile (the slow part of cold start after the
        # first run) is skipped on later container starts too, not just the weight
        # download.
        triton_cache_dir = "/root/hf_cache/triton-cache"
        os.makedirs(triton_cache_dir, exist_ok=True)
        os.environ["TRITON_CACHE_DIR"] = triton_cache_dir

        import logging
        logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        self.logger = logging.getLogger("ModalTranslate")

        self.gpu_auth_token = os.environ.get("GPU_AUTH_TOKEN", "")
        if not self.gpu_auth_token:
            raise RuntimeError(
                f"GPU_AUTH_TOKEN missing. Create the secret first: "
                f"modal secret create {AUTH_SECRET_NAME} GPU_AUTH_TOKEN=<random-value>"
            )

        self.logger.info(f"Starting vLLM OpenAI API server with model: {self.model_name}...")
        vllm_cmd = [
            "python", "-m", "vllm.entrypoints.openai.api_server",
            "--model", self.model_name,
            "--port", "8000",
            "--tensor-parallel-size", "1",
            "--max-model-len", "32768",
            "--gpu-memory-utilization", "0.85",
            "--api-key", self.gpu_auth_token,  # vLLM checks this itself (Bearer auth)
            "--no-enable-log-requests",
        ]

        env = os.environ.copy()
        env["VLLM_USE_FLASHINFER_SAMPLER"] = "0"

        self.vllm_proc = subprocess.Popen(vllm_cmd, env=env)

        import httpx
        vllm_ready = False
        self.logger.info("Waiting for vLLM API server to start...")
        # Up to 20 minutes: 35B MoE + GDN linear-attention kernels take much longer to
        # cold-start (weight load + first-time Triton kernel autotune/compile) than the
        # old Qwen3-14B dense model did. Repeat cold starts get faster once weights and
        # compiled kernels are cached on the volume.
        for i in range(600):
            try:
                r = httpx.get(
                    "http://localhost:8000/v1/models",
                    headers={"Authorization": f"Bearer {self.gpu_auth_token}"},
                )
                if r.status_code == 200:
                    self.logger.info("vLLM API server is ready!")
                    vllm_ready = True
                    break
            except Exception:
                pass
            time.sleep(2)
            if i % 15 == 0:
                self.logger.info(f"Still waiting for vLLM server... ({i * 2}s elapsed)")

        if not vllm_ready:
            self.vllm_proc.terminate()
            raise RuntimeError("vLLM API server failed to start within timeout.")

    @modal.exit()
    def stop_vllm(self):
        proc = getattr(self, "vllm_proc", None)
        if proc is not None:
            self.logger.info("Stopping vLLM OpenAI API server...")
            proc.terminate()
            proc.wait()

    @modal.web_server(port=8000, startup_timeout=1250)
    def vllm_endpoint(self):
        """Exposes the vLLM OpenAI-compatible server (already running on :8000 from
        start_vllm) as a public URL. vLLM itself enforces the --api-key auth above --
        this decorator only wires the port through, it doesn't need to do anything.
        """

    @modal.asgi_app()
    def mineru_endpoint(self):
        """MinerU layout-parse endpoint (separate from vLLM, but sharing this same GPU
        container). Runs each parse in its own subprocess -- mirrors the isolation the
        local MinerULayoutModel already uses -- so repeated calls on a long-lived warm
        container don't accumulate VRAM leaks from the VLM analyzer.
        """
        from fastapi import FastAPI, UploadFile, File, Header, HTTPException

        web_app = FastAPI()
        expected_token = self.gpu_auth_token

        @web_app.post("/parse")
        async def parse(file: UploadFile = File(...), authorization: str | None = Header(None)):
            if not expected_token or authorization != f"Bearer {expected_token}":
                raise HTTPException(status_code=401, detail="Unauthorized")

            pdf_bytes = await file.read()
            fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
            os.close(fd)
            try:
                with open(tmp_path, "wb") as f:
                    f.write(pdf_bytes)
                pdf_info = _run_mineru_vlm_subprocess(tmp_path, self.logger)
                return {"pdf_info": pdf_info}
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)

        return web_app


def _run_mineru_vlm_subprocess(pdf_path: str, logger) -> list:
    """Run MinerU's VLM layout analyzer in an isolated subprocess (VRAM is not
    reliably freed between in-process calls), matching the approach
    doctranslate.mineru_integration.MinerULayoutModel._run_mineru_locally already
    uses for the same reason.
    """
    import json

    fd, temp_json_path = tempfile.mkstemp(suffix=".json")
    os.close(fd)

    script = f"""
import os
import sys
import json
import tempfile
from mineru.backend.vlm.vlm_analyze import doc_analyze as vlm_doc_analyze
from mineru.data.data_reader_writer import FileBasedDataWriter

pdf_path = {pdf_path!r}
temp_json_path = {temp_json_path!r}

try:
    os.environ["MINERU_MODEL_SOURCE"] = "local"
    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()
    temp_dir = tempfile.mkdtemp()
    image_writer = FileBasedDataWriter(temp_dir)
    middle_json, infer_result = vlm_doc_analyze(
        pdf_bytes,
        image_writer=image_writer,
        backend="transformers"
    )
    result = middle_json.get("pdf_info", [])
    with open(temp_json_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
    sys.exit(0)
except Exception as e:
    print(f"Subprocess Error: {{e}}", file=sys.stderr)
    sys.exit(1)
"""
    try:
        cmd = [sys.executable, "-c", script]
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"

        process = subprocess.run(cmd, env=env)
        if process.returncode == 0:
            with open(temp_json_path, "r", encoding="utf-8") as f:
                return json.load(f)
        logger.error(f"MinerU subprocess failed (code {process.returncode})")
        return []
    except Exception as e:
        logger.error(f"Failed to run MinerU subprocess: {e}")
        return []
    finally:
        if os.path.exists(temp_json_path):
            try:
                os.remove(temp_json_path)
            except Exception:
                pass


@app.function(
    image=image,
    volumes={"/root/hf_cache": volume},
)
def query_cache():
    import sqlite3
    db_path = "/root/hf_cache/babeldoc/cache.v1.db"
    print("Connecting to database:", db_path)
    if not os.path.exists(db_path):
        print("Database file does not exist!")
        return
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = cursor.fetchall()
        print("Tables:", tables)

        cursor.execute("SELECT * FROM _translationcache")
        rows = cursor.fetchall()
        print(f"Total rows in cache: {len(rows)}")
        for row in rows:
            original = row[3]  # original_text
            translation = row[4]  # translation
            if "tiny" in original.lower() or "transformers" in original.lower():
                print(f"ID: {row[0]}, Engine: {row[1]}")
                print(f"Original Text (last 300 chars): {repr(original[-300:])}")
                print(f"Translation Text: {repr(translation)}")
                print("-" * 50)
    except Exception as e:
        print("Error querying database:", e)
    finally:
        conn.close()
