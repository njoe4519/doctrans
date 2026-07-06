import logging
import os
import httpx
import numpy as np
import pymupdf
from collections.abc import Generator
from babeldoc.docvision.base_doclayout import DocLayoutModel, YoloResult, YoloBox
import babeldoc.format.pdf.document_il.il_version_1

logger = logging.getLogger(__name__)

# Map MinerU's block types to BabelDOC doclayout class indices
# Default classes:
# 0: 'title', 1: 'plain text', 2: 'abandon', 3: 'figure', 4: 'figure_caption', 
# 5: 'table', 6: 'table_caption', 7: 'table_footnote', 8: 'isolate_formula', 9: 'formula_caption'
MINERU_CLASS_MAP = {
    "title": 0,
    "text": 1,
    "paragraph": 1,
    "header": 2,
    "footer": 2,
    "abandon": 2,
    "figure": 3,
    "figure_caption": 4,
    "table": 5,
    "table_caption": 6,
    "table_footnote": 7,
    "equation": 8,
    "isolate_formula": 8,
    "formula_caption": 9,
}

class MinerULayoutModel(DocLayoutModel):
    def __init__(self, mineru_api_url: str = None, mineru_api_token: str = None):
        """
        mineru_api_url: URL to a MinerU API endpoint (local, or a remote GPU service).
        mineru_api_token: bearer token sent as `Authorization: Bearer <token>` when
            calling a remote endpoint that requires it. Ignored for local endpoints
            that don't check it.
        """
        self.mineru_api_url = mineru_api_url
        self.mineru_api_token = mineru_api_token
        self._names = {
            0: 'title', 1: 'plain text', 2: 'abandon', 3: 'figure', 4: 'figure_caption',
            5: 'table', 6: 'table_caption', 7: 'table_footnote', 8: 'isolate_formula', 9: 'formula_caption'
        }
        # Load local ONNX model for high-precision text block grouping
        from babeldoc.docvision.doclayout import OnnxModel
        self.onnx_model = OnnxModel.from_pretrained()

    @property
    def stride(self) -> int:
        return 32

    def _call_mineru_api(self, pdf_path: str) -> list:
        """Call a MinerU API (local or remote) to parse the PDF layout."""
        logger.info(f"Sending {pdf_path} to MinerU API: {self.mineru_api_url}")
        try:
            headers = (
                {"Authorization": f"Bearer {self.mineru_api_token}"}
                if self.mineru_api_token
                else None
            )
            with open(pdf_path, "rb") as f:
                files = {"file": f}
                response = httpx.post(
                    self.mineru_api_url, files=files, headers=headers, timeout=600.0
                )
                if response.status_code == 200:
                    return response.json().get("pdf_info", [])
                else:
                    logger.error(f"MinerU API returned status code {response.status_code}: {response.text}")
                    return []
        except Exception as e:
            logger.error(f"Failed to communicate with MinerU API: {e}")
            return []

    def _run_mineru_locally(self, pdf_path: str) -> list:
        """Run MinerU model locally in a separate subprocess to prevent VRAM leakage."""
        logger.info("Running MinerU Pro locally in a separate Python subprocess to preserve VRAM...")
        import tempfile
        import json
        import subprocess
        import sys
        
        # Create temp files for output json
        fd, temp_json_path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        
        # Script content to execute in the subprocess
        script = f"""
import os
import sys
import json
import tempfile
from mineru.backend.vlm.vlm_analyze import doc_analyze as vlm_doc_analyze
from mineru.data.data_reader_writer import FileBasedDataWriter

pdf_path = {repr(pdf_path)}
temp_json_path = {repr(temp_json_path)}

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
            # Execute python script
            cmd = [sys.executable, "-c", script]
            # Inherit environment
            env = os.environ.copy()
            # Set unbuffered output
            env["PYTHONUNBUFFERED"] = "1"
            
            process = subprocess.run(cmd, env=env)
            if process.returncode == 0:
                with open(temp_json_path, "r", encoding="utf-8") as f:
                    pdf_info = json.load(f)
                return pdf_info
            else:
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

    def handle_document(
        self,
        pages: list[babeldoc.format.pdf.document_il.il_version_1.Page],
        mupdf_doc: pymupdf.Document,
        translate_config,
        save_debug_image,
    ) -> Generator[
        tuple[babeldoc.format.pdf.document_il.il_version_1.Page, YoloResult], None, None
    ]:
        pdf_path = mupdf_doc.name
        pdf_info = []

        # Slice PDF to contain only the pages being translated to avoid VLM processing on untranslated pages
        import tempfile
        pages_to_extract = []
        for i in range(len(mupdf_doc)):
            if translate_config.should_translate_page(i + 1):
                pages_to_extract.append(i)

        is_temp = False
        pdf_path_to_use = pdf_path
        if len(pages_to_extract) < len(mupdf_doc) and len(pages_to_extract) > 0:
            try:
                temp_pdf = pymupdf.open(pdf_path)
                temp_pdf.select(pages_to_extract)
                fd, temp_pdf_path = tempfile.mkstemp(suffix=".pdf")
                os.close(fd)
                temp_pdf.save(temp_pdf_path)
                temp_pdf.close()
                pdf_path_to_use = temp_pdf_path
                is_temp = True
            except Exception as e:
                logger.error(f"Failed to slice PDF, using full document: {e}")
                pdf_path_to_use = pdf_path
                pages_to_extract = list(range(len(mupdf_doc)))

        try:
            if self.mineru_api_url:
                pdf_info = self._call_mineru_api(pdf_path_to_use)
            else:
                pdf_info = self._run_mineru_locally(pdf_path_to_use)
        finally:
            if is_temp and os.path.exists(pdf_path_to_use):
                try:
                    os.remove(pdf_path_to_use)
                except Exception:
                    pass

        # Convert MinerU's output into YoloResults format for each page
        blocks_by_page = {}
        for page_data in pdf_info:
            sliced_page_idx = page_data.get("page_idx", 0)
            # Map sliced index back to original index
            if is_temp and sliced_page_idx < len(pages_to_extract):
                page_idx = pages_to_extract[sliced_page_idx]
            else:
                page_idx = sliced_page_idx
                
            # The blocks of layout elements are in page_data["para_blocks"]
            blocks_by_page[page_idx] = page_data.get("para_blocks", [])

        for page in pages:
            translate_config.raise_if_cancelled()
            page_num = page.page_number
            mineru_blocks = blocks_by_page.get(page_num, [])

            # Page size in points
            mupdf_page = mupdf_doc[page_num]
            page_width = mupdf_page.rect.width
            page_height = mupdf_page.rect.height

            # Run native ONNX layout model locally on page image to get high-precision text paragraph boxes
            pix = mupdf_page.get_pixmap()
            image = np.frombuffer(pix.samples, np.uint8).reshape(
                pix.height,
                pix.width,
                3,
            )[:, :, ::-1]  # RGB format for the ONNX model

            onnx_results = self.onnx_model.predict(image)
            onnx_result = onnx_results[0]

            final_boxes: list[YoloBox] = []

            # 1. Add ALL blocks from MinerU -- tables/figures/formulas *and*
            # text/title. MinerU's own text detection (plus its `index` --
            # a real solved-for reading order across columns/tables/figures,
            # not just this block's own array position) is more reliable
            # than re-detecting text boxes from a rasterized page image via
            # ONNX, so prefer it outright instead of only ever taking
            # non-text elements from MinerU and always re-deriving text
            # boxes from ONNX.
            mineru_boxes = []
            for b in mineru_blocks:
                bbox = b.get("bbox")
                block_type = b.get("type", "text")
                if not bbox or len(bbox) != 4:
                    continue
                cls_idx = MINERU_CLASS_MAP.get(block_type, 1)
                x0 = float(bbox[0])
                y0 = float(bbox[1])
                x1 = float(bbox[2])
                y1 = float(bbox[3])
                # np.float32, not a plain float -- downstream (layout_parser.py)
                # calls .item() on box.conf, matching the type ONNX/RPC boxes
                # already carry via their own numpy boxes_data path.
                conf = np.float32(b.get("score", 0.9))
                reading_order = b.get("index")
                mineru_boxes.append([x0, y0, x1, y1])
                final_boxes.append(
                    YoloBox(
                        xyxy=np.array([x0, y0, x1, y1], dtype=np.float32),
                        conf=conf,
                        cls=cls_idx,
                        reading_order=reading_order,
                    )
                )

            # 2. Add text elements from native ONNX model only where MinerU
            # didn't already detect something at that location -- fills gaps
            # in MinerU's coverage instead of duplicating it. These have no
            # known reading order (MinerU didn't place them).
            for box in onnx_result.boxes:
                x0, y0, x1, y1 = box.xyxy
                conf = box.conf
                cls = int(box.cls)

                if cls in (0, 1, 2, 10):
                    # Scale coordinates from image pixels to PDF page points
                    pdf_x0 = float(x0 * page_width / pix.width)
                    pdf_y0 = float(y0 * page_height / pix.height)
                    pdf_x1 = float(x1 * page_width / pix.width)
                    pdf_y1 = float(y1 * page_height / pix.height)

                    # Map contact class (10) to plain text (1)
                    if cls == 10:
                        cls = 1

                    # Check overlap ratio with MinerU blocks (any class)
                    overlaps = False
                    for m_box in mineru_boxes:
                        mx0, my0, mx1, my1 = m_box[:4]
                        int_x0 = max(pdf_x0, mx0)
                        int_y0 = max(pdf_y0, my0)
                        int_x1 = min(pdf_x1, mx1)
                        int_y1 = min(pdf_y1, my1)

                        if int_x1 > int_x0 and int_y1 > int_y0:
                            int_area = (int_x1 - int_x0) * (int_y1 - int_y0)
                            onnx_area = (pdf_x1 - pdf_x0) * (pdf_y1 - pdf_y0)
                            if onnx_area > 0 and (int_area / onnx_area) > 0.4:
                                overlaps = True
                                break

                    if not overlaps:
                        final_boxes.append(
                            YoloBox(
                                xyxy=np.array(
                                    [pdf_x0, pdf_y0, pdf_x1, pdf_y1], dtype=np.float32
                                ),
                                conf=conf,
                                cls=cls,
                            )
                        )

            yolo_result = YoloResult(boxes=final_boxes, names=self._names)

            # Draw debug image if debug mode is active
            save_debug_image(image, yolo_result, page_num + 1)

            yield page, yolo_result
