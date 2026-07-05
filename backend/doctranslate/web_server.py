import os
import time
import uuid
import shutil
import logging
import asyncio
from pathlib import Path

def load_dotenv():
    """Load env variables from .env in the project root folder if present."""
    root_dir = Path(__file__).resolve().parent.parent.parent
    env_path = root_dir / ".env"
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    if key and val:
                        os.environ[key] = val

load_dotenv()
from typing import Dict, Any, Optional
from fastapi import FastAPI, UploadFile, File, Form, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Imports from doctranslate
from doctranslate.schema import UnifiedDocument
from doctranslate.translator import OllamaTranslator
from doctranslate.parsers.docx_parser import parse_docx
from doctranslate.exporters.docx_exporter import export_docx
from doctranslate.parsers.pptx_parser import parse_pptx
from doctranslate.exporters.pptx_exporter import export_pptx
from doctranslate.parsers.epub_parser import parse_epub
from doctranslate.exporters.epub_exporter import export_epub
from doctranslate.parsers.html_parser import parse_html, parse_html_file
from doctranslate.exporters.html_exporter import export_html_file

# Imports from BabelDOC
from babeldoc.format.pdf.translation_config import TranslationConfig, WatermarkOutputMode
from babeldoc.translator.translator import OpenAITranslator, set_translate_rate_limiter
from doctranslate.translator_factory import build_translator
from babeldoc.docvision.doclayout import OnnxModel
import babeldoc.format.pdf.high_level
from doctranslate.mineru_integration import MinerULayoutModel

# Setup logging
logger = logging.getLogger("DocTranslateWeb")

app = FastAPI(title="DocTranslate API")

# Enable CORS for frontend development server
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Directories
WORKSPACE_DIR = Path(__file__).resolve().parent.parent.parent
UPLOAD_DIR = WORKSPACE_DIR / "doctranslate_uploads"
OUTPUT_DIR = WORKSPACE_DIR / "doctranslate_outputs"
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# In-memory database of tasks
# Structure: { task_id: { "status": "processing" | "done" | "error", "progress": 0-100, "stage": "parsing" | "translating" | "done", "error": str, "file_name": str, "ext": str, "lang_in": str, "lang_out": str, "mode": str, "output_files": { "mono": str, "dual": str }, "created_at": float, "size_bytes": int } }
tasks_db: Dict[str, Dict[str, Any]] = {}

class SettingsModel(BaseModel):
    ollama_model: str = os.environ.get("OLLAMA_MODEL", "qwen2.5:8b")
    ollama_url: str = os.environ.get("OLLAMA_URL", "http://localhost:11434/v1")
    api_key: Optional[str] = os.environ.get("API_KEY", "ollama")
    mineru_api: Optional[str] = None
    # Disables the <think> block on reasoning-capable local models (e.g.
    # Gemma 4) via Ollama's `think` toggle. No effect on non-reasoning models.
    no_think: bool = False
    # URLs of the two GPU-only endpoints exposed by `modal deploy
    # backend/doctranslate/modal_runner.py` (vLLM chat + MinerU parse). The babeldoc
    # pipeline itself still runs on this machine -- only these two calls go to Modal,
    # so Modal only bills for actual GPU time.
    modal_vllm_url: Optional[str] = None
    modal_mineru_url: Optional[str] = None
    modal_gpu_token: Optional[str] = None
    use_cloud: bool = False
    cloud_model: str = "Qwen/Qwen3.6-35B-A3B"

# Default settings
global_settings = {
    "ollama_model": os.environ.get("OLLAMA_MODEL", "qwen2.5:8b"),
    "ollama_url": os.environ.get("OLLAMA_URL", "http://localhost:11434/v1"),
    "api_key": os.environ.get("API_KEY", "ollama"),
    "mineru_api": "",
    "no_think": False,
    "modal_vllm_url": os.environ.get("MODAL_VLLM_URL", ""),
    "modal_mineru_url": os.environ.get("MODAL_MINERU_URL", ""),
    "modal_gpu_token": os.environ.get("MODAL_GPU_TOKEN", ""),
    # Must be explicitly opted into via the Settings UI -- do not auto-enable
    # just because MODAL_VLLM_URL happens to be configured in .env.
    "use_cloud": False,
    "cloud_model": "Qwen/Qwen3.6-35B-A3B",
}

@app.get("/api/settings")
def get_settings():
    return global_settings

@app.post("/api/settings")
def save_settings(settings: SettingsModel):
    global_settings["ollama_model"] = settings.ollama_model
    global_settings["ollama_url"] = settings.ollama_url
    global_settings["api_key"] = settings.api_key or "ollama"
    global_settings["mineru_api"] = settings.mineru_api or ""
    global_settings["no_think"] = settings.no_think
    global_settings["modal_vllm_url"] = settings.modal_vllm_url or ""
    global_settings["modal_mineru_url"] = settings.modal_mineru_url or ""
    global_settings["modal_gpu_token"] = settings.modal_gpu_token or ""
    global_settings["use_cloud"] = settings.use_cloud
    global_settings["cloud_model"] = settings.cloud_model

    return {"status": "success", "settings": global_settings}

@app.get("/api/tasks/{task_id}")
def get_task_status(task_id: str):
    if task_id not in tasks_db:
        raise HTTPException(status_code=404, detail="Task not found")
    return tasks_db[task_id]

@app.get("/api/tasks")
def list_tasks():
    tasks = [{"id": k, **v} for k, v in tasks_db.items()]
    tasks.sort(key=lambda t: t.get("created_at", 0), reverse=True)
    return tasks

async def run_pdf_translation(task_id: str, input_path: str, lang_in: str, lang_out: str, mode: str, ollama_model: str, ollama_url: str, api_key: str, mineru_api: str):
    """Asynchronously execute PDF translation.

    The babeldoc pipeline (parsing, paragraph building, typesetting, rendering)
    always runs locally on this machine -- it's CPU-bound and doesn't need a GPU.
    When `use_cloud` is on, only the translation and layout-detection calls are
    routed to the GPU-only endpoints deployed via
    backend/doctranslate/modal_runner.py, so Modal only bills for actual GPU
    inference time instead of local CPU work too.
    """
    try:
        tasks_db[task_id]["stage"] = "parsing"
        tasks_db[task_id]["progress"] = 5

        if global_settings.get("use_cloud"):
            vllm_url = global_settings.get("modal_vllm_url")
            mineru_url = global_settings.get("modal_mineru_url")
            gpu_token = global_settings.get("modal_gpu_token")
            if not vllm_url or not gpu_token:
                raise RuntimeError(
                    "Cloud GPU is enabled but modal_vllm_url/modal_gpu_token are not "
                    "set. Run `modal deploy backend/doctranslate/modal_runner.py` and "
                    "put the printed URLs + your GPU_AUTH_TOKEN into Settings."
                )
            logger.info(f"Task {task_id}: using Modal GPU endpoint {vllm_url}")
            translator = OpenAITranslator(
                lang_in=lang_in,
                lang_out=lang_out,
                model=global_settings.get("cloud_model", "Qwen/Qwen3.6-35B-A3B"),
                base_url=vllm_url,
                api_key=gpu_token,
                ignore_cache=True,
            )
            if mineru_url:
                doc_layout_model = MinerULayoutModel(
                    mineru_api_url=mineru_url, mineru_api_token=gpu_token
                )
            else:
                doc_layout_model = OnnxModel.from_pretrained()
        else:
            # 1. Initialize Ollama OpenAI Translator. If OPENROUTER_API_KEY
            # is set, this is wrapped in a fallback chain that tries a
            # couple of free OpenRouter models first -- see
            # translator_factory.build_translator.
            translator = build_translator(
                lang_in=lang_in,
                lang_out=lang_out,
                model=ollama_model,
                base_url=ollama_url,
                api_key=api_key,
                ignore_cache=True,
                think=False if global_settings.get("no_think") else None,
            )

            # 2. Setup layout model. ONNX is the default -- MinerU's raw table
            # bbox currently suppresses BabelDOC's own (more granular) text
            # detection inside table regions and produces worse results (see
            # project notes). Only opt into MinerU by explicitly setting a
            # MinerU API URL in Settings.
            if mineru_api:
                logger.info(f"Using MinerU 2.5 Pro adapter with API: {mineru_api}")
                doc_layout_model = MinerULayoutModel(mineru_api_url=mineru_api)
            else:
                doc_layout_model = OnnxModel.from_pretrained()

        no_dual = mode == "mono"
        no_mono = mode == "dual"

        # A separate global rate limiter (hardcoded to 5 req/s) also gates every
        # translation call regardless of pool_max_workers below.
        set_translate_rate_limiter(8)

        # 3. Create Translation Config
        config = TranslationConfig(
            input_file=input_path,
            font=None,
            output_dir=str(OUTPUT_DIR),
            translator=translator,
            term_extraction_translator=translator,
            debug=False,
            lang_in=lang_in,
            lang_out=lang_out,
            no_dual=no_dual,
            no_mono=no_mono,
            doc_layout_model=doc_layout_model,
            # babeldoc defaults to qps=1 (fully sequential) -- fine for a single
            # local GPU, needlessly slow for a cloud API. 8 is a safe default;
            # local Ollama on a small GPU is compute-bound so this doesn't hurt.
            # (The global rate limiter is also raised below -- it gates every
            # call independently of pool_max_workers.)
            qps=8,
            pool_max_workers=8,
            # See project notes: same-as-input output is normally treated as a
            # failed translation and retried via a fallback prompt that doesn't
            # know about Structure Rule 5 (keep bibliography entries
            # unchanged) -- disable that safety net so the rule holds.
            disable_same_text_fallback=True,
            watermark_output_mode=WatermarkOutputMode.NoWatermark,
            auto_extract_glossary=False,
        )

        # Initialize font mapper
        babeldoc.format.pdf.high_level.init()
        if hasattr(doc_layout_model, "init_font_mapper"):
            doc_layout_model.init_font_mapper(config)

        # 4. Consume events from async_translate
        async for event in babeldoc.format.pdf.high_level.async_translate(config):
            if event["type"] == "progress_update":
                tasks_db[task_id]["progress"] = int(event["overall_progress"])
                # Map stages: "ILTranslator" or "Translate Paragraphs" -> translating, otherwise parsing
                stage_name = event["stage"]
                if "Translate Paragraphs" in stage_name or "ILTranslator" in stage_name:
                    tasks_db[task_id]["stage"] = "translating"
                else:
                    tasks_db[task_id]["stage"] = "parsing"
            elif event["type"] == "error":
                raise RuntimeError(event["error"])
            elif event["type"] == "finish":
                res = event["translate_result"]
                
                # Retrieve output files generated
                outputs = {}
                if res.mono_pdf_path and os.path.exists(res.mono_pdf_path):
                    # Move to output dir if not already there, and store relative name
                    outputs["mono"] = os.path.basename(res.mono_pdf_path)
                if res.dual_pdf_path and os.path.exists(res.dual_pdf_path):
                    outputs["dual"] = os.path.basename(res.dual_pdf_path)

                tasks_db[task_id]["output_files"] = outputs
                tasks_db[task_id]["status"] = "done"
                tasks_db[task_id]["stage"] = "done"
                tasks_db[task_id]["progress"] = 100
                logger.info(f"PDF task {task_id} completed successfully.")
                break

    except Exception as e:
        logger.error(f"Error in PDF translation task {task_id}: {e}")
        tasks_db[task_id]["status"] = "error"
        tasks_db[task_id]["error"] = str(e)

def run_reflowable_translation(task_id: str, input_path: str, lang_in: str, lang_out: str, mode: str, ollama_model: str, ollama_url: str, api_key: str):
    """Synchronously runs translation for reflowable formats in a background thread."""
    try:
        tasks_db[task_id]["stage"] = "parsing"
        tasks_db[task_id]["progress"] = 15

        ext = os.path.splitext(input_path.lower())[1]

        # 1. Parse original file
        if ext == ".docx":
            unified_doc = parse_docx(input_path)
        elif ext == ".pptx":
            unified_doc = parse_pptx(input_path)
        elif ext == ".epub":
            unified_doc = parse_epub(input_path)
        elif ext in [".html", ".htm"]:
            unified_doc = parse_html_file(input_path)
        else:
            raise ValueError(f"Unsupported format: {ext}")

        tasks_db[task_id]["progress"] = 35
        tasks_db[task_id]["stage"] = "translating"

        # 2. Extract translatable blocks
        blocks_to_translate = []
        def collect_blocks(blocks):
            for block in blocks:
                if block.content and block.type != "table":
                    blocks_to_translate.append(block)
                if block.table_rows:
                    for row in block.table_rows:
                        for cell in row:
                            collect_blocks(cell)
        collect_blocks(unified_doc.blocks)

        if not blocks_to_translate:
            # Nothing to translate, copy original to output
            tasks_db[task_id]["progress"] = 90
            tasks_db[task_id]["stage"] = "exporting"
            outputs = {}
            for m in ["mono", "dual"]:
                out_name = f"{task_id}.{m}{ext}"
                shutil.copy2(input_path, OUTPUT_DIR / out_name)
                outputs[m] = out_name
            tasks_db[task_id]["output_files"] = outputs
            tasks_db[task_id]["status"] = "done"
            tasks_db[task_id]["stage"] = "done"
            tasks_db[task_id]["progress"] = 100
            return

        # 3. Initialize Ollama Translator
        translator = OllamaTranslator(
            model_name=ollama_model,
            base_url=ollama_url,
            api_key=api_key,
            lang_in=lang_in,
            lang_out=lang_out,
            think=False if global_settings.get("no_think") else None,
        )

        # 4. Translate blocks page-by-page/element-by-element with progress tracking
        total = len(blocks_to_translate)
        for idx, block in enumerate(blocks_to_translate):
            block.translated_content = translator.translate_text(block.content)
            # Update progress between 35% and 85%
            pct = 35 + int((idx + 1) / total * 50)
            tasks_db[task_id]["progress"] = pct

        tasks_db[task_id]["stage"] = "exporting"
        tasks_db[task_id]["progress"] = 90

        # 5. Export outputs
        outputs = {}
        modes_to_export = ["mono", "dual"] if mode == "both" else [mode]

        base_name = os.path.splitext(os.path.basename(input_path))[0]

        for m in modes_to_export:
            out_name = f"{base_name}.{lang_out}.{m}{ext}"
            out_path = OUTPUT_DIR / out_name
            
            if ext == ".docx":
                export_docx(input_path, str(out_path), unified_doc, mode=m)
            elif ext == ".pptx":
                export_pptx(input_path, str(out_path), unified_doc, mode=m)
            elif ext == ".epub":
                export_epub(input_path, str(out_path), unified_doc, mode=m)
            elif ext in [".html", ".htm"]:
                export_html_file(input_path, str(out_path), unified_doc, mode=m)
                
            outputs[m] = out_name

        tasks_db[task_id]["output_files"] = outputs
        tasks_db[task_id]["status"] = "done"
        tasks_db[task_id]["stage"] = "done"
        tasks_db[task_id]["progress"] = 100
        logger.info(f"Reflowable task {task_id} completed successfully.")

    except Exception as e:
        logger.error(f"Error in reflowable task {task_id}: {e}")
        tasks_db[task_id]["status"] = "error"
        tasks_db[task_id]["error"] = str(e)

@app.post("/api/translate")
def translate_file_endpoint(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    lang_in: str = Form("en"),
    lang_out: str = Form("vi"),
    mode: str = Form("both"),  # "mono", "dual", "both"
    ollama_model: Optional[str] = Form(None),
    ollama_url: Optional[str] = Form(None),
    api_key: Optional[str] = Form(None),
    mineru_api: Optional[str] = Form(None),
):
    # Determine settings
    model = ollama_model if ollama_model else global_settings["ollama_model"]
    url = ollama_url if ollama_url else global_settings["ollama_url"]
    key = api_key if api_key else global_settings["api_key"]
    m_api = mineru_api if mineru_api is not None else global_settings["mineru_api"]

    # Generate task ID
    task_id = str(uuid.uuid4())
    ext = os.path.splitext(file.filename.lower())[1]
    
    # Save input file
    input_filename = f"{task_id}_input{ext}"
    input_path = UPLOAD_DIR / input_filename
    
    with open(input_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    # Initialize task status
    tasks_db[task_id] = {
        "id": task_id,
        "status": "processing",
        "progress": 0,
        "stage": "upload",
        "error": None,
        "file_name": file.filename,
        "ext": ext,
        "lang_in": lang_in,
        "lang_out": lang_out,
        "mode": mode,
        "output_files": {},
        "created_at": time.time(),
        "size_bytes": input_path.stat().st_size,
    }

    # Queue background task
    if ext == ".pdf":
        background_tasks.add_task(
            lambda: asyncio.run(
                run_pdf_translation(task_id, str(input_path), lang_in, lang_out, mode, model, url, key, m_api)
            )
        )
    else:
        background_tasks.add_task(
            run_reflowable_translation, task_id, str(input_path), lang_in, lang_out, mode, model, url, key
        )

    return {"status": "success", "task_id": task_id}

@app.get("/api/download/{task_id}/{mode}")
def download_file(task_id: str, mode: str):
    if task_id not in tasks_db:
        raise HTTPException(status_code=404, detail="Task not found")
    
    task = tasks_db[task_id]
    if task["status"] != "done":
        raise HTTPException(status_code=400, detail="Task is not finished")

    filename = task["output_files"].get(mode)
    if not filename:
        raise HTTPException(status_code=404, detail=f"Output file in '{mode}' mode not found.")

    file_path = OUTPUT_DIR / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File has been deleted from server.")

    return FileResponse(
        path=file_path,
        filename=filename,
        media_type="application/octet-stream"
    )

# Serve built React frontend if it exists
frontend_dist = WORKSPACE_DIR / "frontend" / ".output" / "public"
if not frontend_dist.exists():
    frontend_dist = WORKSPACE_DIR / "frontend" / "dist" / "client"

if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
    logger.info(f"Mounted frontend assets from {frontend_dist}")
else:
    logger.warning(f"Frontend assets not found at {frontend_dist}. API endpoints only are active.")
