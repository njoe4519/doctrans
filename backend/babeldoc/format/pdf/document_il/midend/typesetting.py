from __future__ import annotations

import copy
import logging
import re
import statistics
import unicodedata
from functools import cache

import pymupdf
import regex
from rtree import index

from babeldoc.const import WATERMARK_VERSION
from babeldoc.format.pdf.document_il import Box
from babeldoc.format.pdf.document_il import PdfCharacter
from babeldoc.format.pdf.document_il import PdfCurve
from babeldoc.format.pdf.document_il import PdfForm
from babeldoc.format.pdf.document_il import PdfFormula
from babeldoc.format.pdf.document_il import PdfParagraphComposition
from babeldoc.format.pdf.document_il import PdfStyle
from babeldoc.format.pdf.document_il import il_version_1
from babeldoc.format.pdf.document_il.utils.fontmap import FontMapper
from babeldoc.format.pdf.document_il.utils.formular_helper import update_formula_data
from babeldoc.format.pdf.document_il.utils.layout_helper import box_to_tuple
from babeldoc.format.pdf.translation_config import TranslationConfig
from babeldoc.format.pdf.translation_config import WatermarkOutputMode

logger = logging.getLogger(__name__)

LINE_BREAK_REGEX = regex.compile(
    r"^["
    r"a-z"
    r"A-Z"
    r"0-9"
    r"\u00C0-\u00FF"  # Latin-1 Supplement
    r"\u0100-\u017F"  # Latin Extended A
    r"\u0180-\u024F"  # Latin Extended B
    r"\u1E00-\u1EFF"  # Latin Extended Additional
    r"\u2C60-\u2C7F"  # Latin Extended C
    r"\uA720-\uA7FF"  # Latin Extended D
    r"\uAB30-\uAB6F"  # Latin Extended E
    r"\u0250-\u02A0"  # IPA Extensions
    r"\u0400-\u04FF"  # Cyrillic
    r"\u0300-\u036F"  # Combining Diacritical Marks
    r"\u0500-\u052F"  # Cyrillic Supplement
    r"\u0370-\u03FF"  # Greek and Coptic
    r"\u2DE0-\u2DFF"  # Cyrillic Extended-A
    r"\uA650-\uA69F"  # Cyrillic Extended-B
    r"\u1200-\u137F"  # Ethiopic
    r"\u1380-\u139F"  # Ethiopic Supplement
    r"\u2D80-\u2DDF"  # Ethiopic Extended
    r"\uAB00-\uAB2F"  # Ethiopic Extended-A
    r"\U0001E7E0-\U0001E7FF"  # Ethiopic Extended-B
    r"\u0E80-\u0EFF"  # Lao
    r"\u0D00-\u0D7F"  # Malayalam
    r"\u0A80-\u0AFF"  # Gujarati
    r"\u0E00-\u0E7F"  # Thai
    r"\u1000-\u109F"  # Myanmar
    r"\uAA60-\uAA7F"  # Myanmar Extended-A
    r"\uA9E0-\uA9FF"  # Myanmar Extended-B
    r"\U000116D0-\U000116FF"  # Myanmar Extended-C
    r"\u0B80-\u0BFF"  # Tamil
    r"\u0C00-\u0C7F"  # Telugu
    r"\u0B00-\u0B7F"  # Oriya
    r"\u0530-\u058F"  # Armenian
    r"\u10A0-\u10FF"  # Georgian
    r"\u1C90-\u1CBF"  # Georgian Extended
    r"\u2D00-\u2D2F"  # Georgian Supplement
    r"\u1780-\u17FF"  # Khmer
    r"\u19E0-\u19FF"  # Khmer Symbols
    r"\U00010B00-\U00010B3F"  # Avestan
    r"\u1D00-\u1D7F"  # Phonetic Extensions
    r"\u1400-\u167F"  # Unified Canadian Aboriginal Syllabics
    r"\u0B00-\u0B7F"  # Oriya
    r"\u0780-\u07BF"  # Thaana
    r"\U0001E900-\U0001E95F"  # Adlam
    r"\u1C80-\u1C8F"  # Cyrillic Extended-C
    r"\U0001E030-\U0001E08F"  # Cyrillic Extended-D
    r"\uA000-\uA48F"  # Yi Syllables
    r"\uA490-\uA4CF"  # Yi Radicals
    r"'"
    r"-"  # Hyphen
    r"·"  # Middle Dot (U+00B7) For Català
    r"ʻ"  # Spacing Modifier Letters U+02BB
    r"]+$"
)


class TypesettingUnit:
    def __str__(self):
        return self.try_get_unicode() or ""

    def __init__(
        self,
        char: PdfCharacter | None = None,
        formular: PdfFormula | None = None,
        unicode: str | None = None,
        font: pymupdf.Font | None = None,
        original_font: il_version_1.PdfFont | None = None,
        font_size: float | None = None,
        style: PdfStyle | None = None,
        xobj_id: int | None = None,
        debug_info: bool = False,
    ):
        assert (char is not None) + (formular is not None) + (
            unicode is not None
        ) == 1, "Only one of chars and formular can be not None"
        self.char = char
        self.formular = formular
        self.unicode = unicode
        self.x = None
        self.y = None
        self.scale = None
        self.debug_info = debug_info

        # Cache variables
        self.box_cache: Box | None = None
        self.can_break_line_cache: bool | None = None
        self.is_cjk_char_cache: bool | None = None
        self.mixed_character_blacklist_cache: bool | None = None
        self.is_space_cache: bool | None = None
        self.is_hung_punctuation_cache: bool | None = None
        self.is_cannot_appear_in_line_end_punctuation_cache: bool | None = None
        self.can_passthrough_cache: bool | None = None
        self.width_cache: float | None = None
        self.height_cache: float | None = None

        self.font_size: float | None = None

        if unicode:
            assert font_size, "Font size must be provided when unicode is provided"
            assert style, "Style must be provided when unicode is provided"
            assert len(unicode) == 1, "Unicode must be a single character"
            assert xobj_id is not None, (
                "Xobj id must be provided when unicode is provided"
            )

            self.font = font
            if font is not None and hasattr(font, "font_id"):
                self.font_id = font.font_id
            else:
                self.font_id = "base"
            if original_font:
                self.original_font = original_font
            else:
                self.original_font = None

            self.font_size = font_size
            self.style = style
            self.xobj_id = xobj_id

    def try_resue_cache(self, old_tu: TypesettingUnit):
        if old_tu.is_cjk_char_cache is not None:
            self.is_cjk_char_cache = old_tu.is_cjk_char_cache

        if old_tu.can_break_line_cache is not None:
            self.can_break_line_cache = old_tu.can_break_line_cache

        if old_tu.is_space_cache is not None:
            self.is_space_cache = old_tu.is_space_cache

        if old_tu.is_hung_punctuation_cache is not None:
            self.is_hung_punctuation_cache = old_tu.is_hung_punctuation_cache

        if old_tu.is_cannot_appear_in_line_end_punctuation_cache is not None:
            self.is_cannot_appear_in_line_end_punctuation_cache = (
                old_tu.is_cannot_appear_in_line_end_punctuation_cache
            )

        if old_tu.can_passthrough_cache is not None:
            self.can_passthrough_cache = old_tu.can_passthrough_cache

        if old_tu.mixed_character_blacklist_cache is not None:
            self.mixed_character_blacklist_cache = (
                old_tu.mixed_character_blacklist_cache
            )

    def try_get_unicode(self) -> str | None:
        if self.char:
            return self.char.char_unicode
        elif self.formular:
            return None
        elif self.unicode:
            return self.unicode

    @property
    def mixed_character_blacklist(self):
        if self.mixed_character_blacklist_cache is None:
            self.mixed_character_blacklist_cache = self.calc_mixed_character_blacklist()

        return self.mixed_character_blacklist_cache

    def calc_mixed_character_blacklist(self):
        unicode = self.try_get_unicode()
        if unicode:
            return unicode in [
                "。",
                "，",
                "：",
                "？",
                "！",
            ]
        return False

    @property
    def can_break_line(self):
        if self.can_break_line_cache is None:
            self.can_break_line_cache = self.calc_can_break_line()

        return self.can_break_line_cache

    def calc_can_break_line(self):
        unicode = self.try_get_unicode()
        if not unicode:
            return True
        if LINE_BREAK_REGEX.match(unicode):
            return False
        return True

    @property
    def is_cjk_char(self):
        if self.is_cjk_char_cache is None:
            self.is_cjk_char_cache = self.calc_is_cjk_char()

        return self.is_cjk_char_cache

    def calc_is_cjk_char(self):
        if self.formular:
            return False
        unicode = self.try_get_unicode()
        if not unicode:
            return False
        if "(cid" in unicode:
            return False
        if len(unicode) > 1:
            return False
        assert len(unicode) == 1, "Unicode must be a single character"
        if unicode in [
            "（",
            "）",
            "【",
            "】",
            "《",
            "》",
            "〔",
            "〕",
            "〈",
            "〉",
            "〖",
            "〗",
            "「",
            "」",
            "『",
            "』",
            "、",
            "。",
            "：",
            "？",
            "！",
            "，",
        ]:
            return True
        if unicode:
            if re.match(
                r"^["
                r"\u3000-\u303f"  # CJK Symbols and Punctuation
                r"\u3040-\u309f"  # Hiragana
                r"\u30a0-\u30ff"  # Katakana
                r"\u3100-\u312f"  # Bopomofo
                r"\uac00-\ud7af"  # Hangul Syllables
                r"\u1100-\u11ff"  # Hangul Jamo
                r"\u3130-\u318f"  # Hangul Compatibility Jamo
                r"\ua960-\ua97f"  # Hangul Jamo Extended-A
                r"\ud7b0-\ud7ff"  # Hangul Jamo Extended-B
                r"\u3190-\u319f"  # Kanbun
                r"\u3200-\u32ff"  # Enclosed CJK Letters and Months
                r"\u3300-\u33ff"  # CJK Compatibility
                r"\ufe30-\ufe4f"  # CJK Compatibility Forms
                r"\u4e00-\u9fff"  # CJK Unified Ideographs
                r"\u2e80-\u2eff"  # CJK Radicals Supplement
                r"\u31c0-\u31ef"  # CJK Strokes
                r"\u2f00-\u2fdf"  # Kangxi Radicals
                r"\ufe10-\ufe1f"  # Vertical Forms
                r"]+$",
                unicode,
            ):
                return True
            try:
                unicodedata_name = unicodedata.name(unicode)
                return (
                    "CJK UNIFIED IDEOGRAPH" in unicodedata_name
                    or "FULLWIDTH" in unicodedata_name
                )
            except ValueError:
                return False
        return False

    @property
    def is_space(self):
        if self.is_space_cache is None:
            self.is_space_cache = self.calc_is_space()

        return self.is_space_cache

    def calc_is_space(self):
        if self.formular:
            return False
        unicode = self.try_get_unicode()
        return unicode == " "

    @property
    def is_hung_punctuation(self):
        if self.is_hung_punctuation_cache is None:
            self.is_hung_punctuation_cache = self.calc_is_hung_punctuation()

        return self.is_hung_punctuation_cache

    def calc_is_hung_punctuation(self):
        if self.formular:
            return False
        unicode = self.try_get_unicode()

        if unicode:
            return unicode in [
                # 英文标点
                ",",
                ".",
                ":",
                ";",
                "?",
                "!",
                # 中文点号
                "，",  # 逗号
                "。",  # 句号
                "．",  # 全角句号
                "、",  # 顿号
                "：",  # 冒号
                "；",  # 分号
                "！",  # 叹号
                "‼",  # 双叹号
                "？",  # 问号
                "⁇",  # 双问号
                # 结束引号
                "”",  # 右双引号
                "’",  # 右单引号
                "」",  # 右直角单引号
                "』",  # 右直角双引号
                # 结束括号
                ")",  # 右圆括号
                "]",  # 右方括号
                "}",  # 右花括号
                "）",  # 右圆括号
                "〕",  # 右龟甲括号
                "〉",  # 右单书名号
                "】",  # 右黑色方头括号
                "〗",  # 右空白方头括号
                "］",  # 全角右方括号
                "｝",  # 全角右花括号
                # 结束双书名号
                "》",  # 右双书名号
                # 连接号
                "～",  # 全角波浪号
                "-",  # 连字符减号
                "–",  # 短破折号 (EN DASH)
                "—",  # 长破折号 (EM DASH)
                # 间隔号
                "·",  # 中间点
                "・",  # 片假名中间点
                "‧",  # 连字点
                # 分隔号
                "/",  # 斜杠
                "／",  # 全角斜杠
                "⁄",  # 分数斜杠
            ]
        return False

    @property
    def is_cannot_appear_in_line_end_punctuation(self):
        if self.is_cannot_appear_in_line_end_punctuation_cache is None:
            self.is_cannot_appear_in_line_end_punctuation_cache = (
                self.calc_is_cannot_appear_in_line_end_punctuation()
            )

        return self.is_cannot_appear_in_line_end_punctuation_cache

    def calc_is_cannot_appear_in_line_end_punctuation(self):
        if self.formular:
            return False
        unicode = self.try_get_unicode()
        if not unicode:
            return False
        return unicode in [
            # 开始引号
            "“",  # 左双引号
            "‘",  # 左单引号
            "「",  # 左直角单引号
            "『",  # 左直角双引号
            # 开始括号
            "(",  # 左圆括号
            "[",  # 左方括号
            "{",  # 左花括号
            "（",  # 左圆括号
            "〔",  # 左龟甲括号
            "〈",  # 左单书名号
            "《",  # 左双书名号
            # 开始单双书名号
            "〖",  # 左空白方头括号
            "〘",  # 左黑色方头括号
            "〚",  # 左单书名号
        ]

    def passthrough(
        self,
    ) -> tuple[list[PdfCharacter], list[PdfCurve], list[PdfForm]]:
        if self.char:
            return [self.char], [], []
        elif self.formular:
            return (
                self.formular.pdf_character,
                self.formular.pdf_curve,
                self.formular.pdf_form,
            )
        elif self.unicode:
            logger.error(f"Cannot passthrough unicode. TypesettingUnit: {self}. ")
            logger.error(f"Cannot passthrough unicode. TypesettingUnit: {self}. ")
            return [], [], []

    @property
    def can_passthrough(self):
        if self.can_passthrough_cache is None:
            self.can_passthrough_cache = self.calc_can_passthrough()

        return self.can_passthrough_cache

    def calc_can_passthrough(self):
        return self.unicode is None

    def calculate_box(self):
        if self.char:
            box = copy.deepcopy(self.char.box)
            if self.char.visual_bbox and self.char.visual_bbox.box:
                box.y = self.char.visual_bbox.box.y
                box.y2 = self.char.visual_bbox.box.y2
                # return self.char.visual_bbox.box

            return box
        elif self.formular:
            return self.formular.box
            # if self.formular.x_offset <= 0.5:
            #     return self.formular.box
            # formular_box = copy.copy(self.formular.box)
            # formular_box.x2 += self.formular.x_advance
            # return formular_box
        elif self.unicode:
            char_width = self.font.char_lengths(self.unicode, self.font_size)[0]
            if self.x is None or self.y is None or self.scale is None:
                return Box(0, 0, char_width, self.font_size)
            return Box(self.x, self.y, self.x + char_width, self.y + self.font_size)

    @property
    def box(self):
        if not self.box_cache:
            self.box_cache = self.calculate_box()

        return self.box_cache

    @property
    def width(self):
        if self.width_cache is None:
            self.width_cache = self.calc_width()

        return self.width_cache

    def calc_width(self):
        box = self.box
        return box.x2 - box.x

    @property
    def height(self):
        if self.height_cache is None:
            self.height_cache = self.calc_height()

        return self.height_cache

    def calc_height(self):
        box = self.box
        return box.y2 - box.y

    def relocate(
        self,
        x: float,
        y: float,
        scale: float,
    ) -> TypesettingUnit:
        """重定位并缩放排版单元

        Args:
            x: 新的 x 坐标
            y: 新的 y 坐标
            scale: 缩放因子

        Returns:
            新的排版单元
        """
        if self.char:
            # 创建新的字符对象
            new_char = PdfCharacter(
                pdf_character_id=self.char.pdf_character_id,
                char_unicode=self.char.char_unicode,
                box=Box(
                    x=x,
                    y=y,
                    x2=x + self.width * scale,
                    y2=y + self.height * scale,
                ),
                pdf_style=PdfStyle(
                    font_id=self.char.pdf_style.font_id,
                    font_size=self.char.pdf_style.font_size * scale,
                    graphic_state=self.char.pdf_style.graphic_state,
                ),
                scale=scale,
                vertical=self.char.vertical,
                advance=self.char.advance * scale if self.char.advance else None,
                debug_info=self.debug_info,
                xobj_id=self.char.xobj_id,
            )
            new_tu = TypesettingUnit(char=new_char)
            new_tu.try_resue_cache(self)
            return new_tu

        elif self.formular:
            # 创建新的公式对象，保持内部字符的相对位置
            new_chars = []
            min_x = self.formular.box.x
            min_y = self.formular.box.y

            for char in self.formular.pdf_character:
                # 计算相对位置
                rel_x = char.box.x - min_x
                rel_y = char.box.y - min_y

                visual_rel_x = char.visual_bbox.box.x - min_x
                visual_rel_y = char.visual_bbox.box.y - min_y

                # 创建新的字符对象
                new_char = PdfCharacter(
                    pdf_character_id=char.pdf_character_id,
                    char_unicode=char.char_unicode,
                    box=Box(
                        x=x + (rel_x + self.formular.x_offset) * scale,
                        y=y + (rel_y + self.formular.y_offset) * scale,
                        x2=x
                        + (rel_x + (char.box.x2 - char.box.x) + self.formular.x_offset)
                        * scale,
                        y2=y
                        + (rel_y + (char.box.y2 - char.box.y) + self.formular.y_offset)
                        * scale,
                    ),
                    visual_bbox=il_version_1.VisualBbox(
                        box=Box(
                            x=x + (visual_rel_x + self.formular.x_offset) * scale,
                            y=y + (visual_rel_y + self.formular.y_offset) * scale,
                            x2=x
                            + (
                                visual_rel_x
                                + (char.visual_bbox.box.x2 - char.visual_bbox.box.x)
                                + self.formular.x_offset
                            )
                            * scale,
                            y2=y
                            + (
                                visual_rel_y
                                + (char.visual_bbox.box.y2 - char.visual_bbox.box.y)
                                + self.formular.y_offset
                            )
                            * scale,
                        ),
                    ),
                    pdf_style=PdfStyle(
                        font_id=char.pdf_style.font_id,
                        font_size=char.pdf_style.font_size * scale,
                        graphic_state=char.pdf_style.graphic_state,
                    ),
                    scale=scale,
                    vertical=char.vertical,
                    advance=char.advance * scale if char.advance else None,
                    xobj_id=char.xobj_id,
                )
                new_chars.append(new_char)

            # Calculate bounding box from new_chars
            min_x = min(char.visual_bbox.box.x for char in new_chars)
            min_y = min(char.visual_bbox.box.y for char in new_chars)
            max_x = max(char.visual_bbox.box.x2 for char in new_chars)
            max_y = max(char.visual_bbox.box.y2 for char in new_chars)

            new_formula = PdfFormula(
                box=Box(
                    x=min_x,
                    y=min_y,
                    x2=max_x,
                    y2=max_y,
                ),
                pdf_character=new_chars,
                x_offset=self.formular.x_offset * scale,
                y_offset=self.formular.y_offset * scale,
                x_advance=self.formular.x_advance * scale,
            )

            # Handle contained curves
            new_curves = []
            for curve in self.formular.pdf_curve:
                new_curve = self._transform_curve_for_relocation(
                    curve,
                    self.formular.box.x,
                    self.formular.box.y,
                    x,
                    y,
                    scale,
                )
                new_curves.append(new_curve)
            new_formula.pdf_curve = new_curves

            # Handle contained forms
            new_forms = []
            for form in self.formular.pdf_form:
                new_form = self._transform_form_for_relocation(
                    form, self.formular.box.x, self.formular.box.y, x, y, scale
                )
                new_forms.append(new_form)
            new_formula.pdf_form = new_forms

            update_formula_data(new_formula)

            new_tu = TypesettingUnit(formular=new_formula)
            new_tu.try_resue_cache(self)
            return new_tu

        elif self.unicode:
            # 对于 Unicode 字符，我们存储新的位置信息
            new_unit = TypesettingUnit(
                unicode=self.unicode,
                font=self.font,
                original_font=self.original_font,
                font_size=self.font_size * scale,
                style=self.style,
                xobj_id=self.xobj_id,
                debug_info=self.debug_info,
            )
            new_unit.x = x
            new_unit.y = y
            new_unit.scale = scale
            new_unit.try_resue_cache(self)
            return new_unit

    def _transform_curve_for_relocation(
        self,
        curve,
        original_formula_x: float,
        original_formula_y: float,
        new_x: float,
        new_y: float,
        scale: float,
    ):
        """Transform a curve for formula relocation."""
        new_curve = PdfCurve(
            box=curve.box,
            graphic_state=curve.graphic_state,
            pdf_path=list(curve.pdf_path),
            pdf_original_path=list(curve.pdf_original_path),
            pdf_original_path_primitive=curve.pdf_original_path_primitive,
            debug_info=curve.debug_info,
            fill_background=curve.fill_background,
            stroke_path=curve.stroke_path,
            evenodd=curve.evenodd,
            passthrough_paint=curve.passthrough_paint,
            xobj_id=curve.xobj_id,
            render_order=curve.render_order,
            ctm=list(curve.ctm),
            relocation_transform=list(curve.relocation_transform),
        )

        if new_curve.box:
            # Calculate relative position to formula's original position (same as chars)
            rel_x = new_curve.box.x - original_formula_x
            rel_y = new_curve.box.y - original_formula_y

            # Apply same transformation as characters
            new_curve.box = Box(
                x=new_x + (rel_x + self.formular.x_offset) * scale,
                y=new_y + (rel_y + self.formular.y_offset) * scale,
                x2=new_x
                + (
                    rel_x
                    + (new_curve.box.x2 - new_curve.box.x)
                    + self.formular.x_offset
                )
                * scale,
                y2=new_y
                + (
                    rel_y
                    + (new_curve.box.y2 - new_curve.box.y)
                    + self.formular.y_offset
                )
                * scale,
            )

        # Set relocation transform instead of modifying original CTM
        translation_x = (
            new_x + self.formular.x_offset * scale - original_formula_x * scale
        )
        translation_y = (
            new_y + self.formular.y_offset * scale - original_formula_y * scale
        )

        # Create relocation transformation matrix
        from babeldoc.format.pdf.document_il.utils.matrix_helper import (
            create_translation_and_scale_matrix,
        )

        relocation_matrix = create_translation_and_scale_matrix(
            translation_x, translation_y, scale
        )
        new_curve.relocation_transform = list(relocation_matrix)

        return new_curve

    def _transform_form_for_relocation(
        self,
        form,
        original_formula_x: float,
        original_formula_y: float,
        new_x: float,
        new_y: float,
        scale: float,
    ):
        """Transform a form for formula relocation."""
        new_form = PdfForm(
            box=form.box,
            graphic_state=form.graphic_state,
            pdf_matrix=form.pdf_matrix,
            pdf_affine_transform=form.pdf_affine_transform,
            pdf_form_subtype=form.pdf_form_subtype,
            xobj_id=form.xobj_id,
            ctm=list(form.ctm),
            relocation_transform=list(form.relocation_transform),
            render_order=form.render_order,
            form_type=form.form_type,
        )

        if new_form.box:
            # Calculate relative position to formula's original position (same as chars)
            rel_x = new_form.box.x - original_formula_x
            rel_y = new_form.box.y - original_formula_y

            # Apply same transformation as characters
            new_form.box = Box(
                x=new_x + (rel_x + self.formular.x_offset) * scale,
                y=new_y + (rel_y + self.formular.y_offset) * scale,
                x2=new_x
                + (rel_x + (new_form.box.x2 - new_form.box.x) + self.formular.x_offset)
                * scale,
                y2=new_y
                + (rel_y + (new_form.box.y2 - new_form.box.y) + self.formular.y_offset)
                * scale,
            )

        # Set relocation transform instead of modifying original matrices
        translation_x = (
            new_x + self.formular.x_offset * scale - original_formula_x * scale
        )
        translation_y = (
            new_y + self.formular.y_offset * scale - original_formula_y * scale
        )

        # Create relocation transformation matrix
        from babeldoc.format.pdf.document_il.utils.matrix_helper import (
            create_translation_and_scale_matrix,
        )

        relocation_matrix = create_translation_and_scale_matrix(
            translation_x, translation_y, scale
        )
        new_form.relocation_transform = list(relocation_matrix)

        return new_form

    def render(
        self,
    ) -> tuple[list[PdfCharacter], list[PdfCurve], list[PdfForm]]:
        """渲染排版单元为 PdfCharacter 列表

        Returns:
            PdfCharacter 列表
        """
        if self.can_passthrough:
            return self.passthrough()
        elif self.unicode:
            assert self.x is not None, (
                "x position must be set, should be set by `relocate`"
            )
            assert self.y is not None, (
                "y position must be set, should be set by `relocate`"
            )
            assert self.scale is not None, (
                "scale must be set, should be set by `relocate`"
            )
            x = self.x
            y = self.y
            # if self.original_font and self.font and hasattr(self.original_font, "descent") and hasattr(self.font, "descent_fontmap"):
            #     original_descent = self.original_font.descent
            #     new_descent = self.font.descent_fontmap
            #     y -= (original_descent - new_descent) * self.font_size / 1000

            # 计算字符宽度
            char_width = self.width

            new_char = PdfCharacter(
                pdf_character_id=self.font.has_glyph(ord(self.unicode)),
                char_unicode=self.unicode,
                box=Box(
                    x=x,  # 使用存储的位置
                    y=y,
                    x2=x + char_width,
                    y2=y + self.font_size,
                ),
                pdf_style=PdfStyle(
                    font_id=self.font_id,
                    font_size=self.font_size,
                    graphic_state=self.style.graphic_state,
                ),
                scale=self.scale,
                vertical=False,
                advance=char_width,
                xobj_id=self.xobj_id,
                debug_info=self.debug_info,
            )
            return [new_char], [], []
        else:
            logger.error(f"Unknown typesetting unit. TypesettingUnit: {self}. ")
            logger.error(f"Unknown typesetting unit. TypesettingUnit: {self}. ")
            return [], [], []


class Typesetting:
    stage_name = "Typesetting"

    def __init__(self, translation_config: TranslationConfig):
        self.font_mapper = FontMapper(translation_config)
        self.translation_config = translation_config
        self.lang_code = self.translation_config.lang_out.upper()
        self.is_cjk = (
            # Why zh-CN/zh-HK/zh-TW here but not zh-Hans and so on?
            # See https://funstory-ai.github.io/BabelDOC/supported_languages/
            ("ZH" in self.lang_code)  # C
            or ("JA" in self.lang_code)
            or ("JP" in self.lang_code)  # J
            or ("KR" in self.lang_code)  # K
            or ("CN" in self.lang_code)
            or ("HK" in self.lang_code)
            or ("TW" in self.lang_code)
        )

    def _is_prominent_title(self, paragraph: il_version_1.PdfParagraph) -> bool:
        """True only for large display headings (a paper/infographic title),
        not every layout_label=='title' paragraph -- section headers like
        "2 Related Work" also get that label but are usually only a couple
        points larger than body text. Giving those the same "protect from
        shrinking" treatment as a big title just means they no longer fit
        their original one-line box at the larger uniform_scale and wrap
        awkwardly instead -- worse than the undersized-heading problem this
        is meant to fix.

        Threshold is relative to this document's own body-text font size
        (computed in preprocess_document), not a fixed point size -- a fixed
        cut like 14pt only works for documents whose body text happens to be
        the 9-11pt this was tuned against; a document set in 18pt body text
        would have every paragraph misclassified as a prominent title."""
        if paragraph.layout_label != "title":
            return False
        font_size = (
            paragraph.pdf_style.font_size
            if (paragraph.pdf_style and paragraph.pdf_style.font_size)
            else 0.0
        )
        body_font_size = getattr(self, "_body_font_size", 11.0)
        return font_size > body_font_size * 1.3

    @staticmethod
    def _is_plain_body_paragraph(paragraph: il_version_1.PdfParagraph) -> bool:
        """True only for ordinary flowing body text -- not a table cell,
        formula, title, caption, or anything else the layout model tags
        separately. Used to widen the row-shift gap ONLY between two
        confirmed plain-text paragraphs (see render_page): tables and
        formulas often sit partially outside their own detected layout
        region (a table's last rows can fall outside the region the layout
        model drew around the table), so excluding them by checking for a
        "table"/"formula" label is unreliable -- requiring BOTH sides to be
        confirmed plain text is the safer, opt-in direction.

        "fallback_line" is included: it's babeldoc's own synthesized layout
        for character clusters the main layout model didn't classify into
        any region (see generate_fallback_line_layout_for_page) -- built
        purely from real text characters, so it can never be a table cell or
        formula the way a real-but-imprecise layout region can be."""
        return paragraph.layout_label in (
            "text",
            "plain text",
            "paragraph_hybrid",
            "fallback_line",
        )

    def preprocess_document(self, document: il_version_1.Document, pbar):
        """预处理文档，获取每个段落的最优缩放因子，不执行实际排版"""
        all_paragraphs: list[il_version_1.PdfParagraph] = []
        # (paragraph, page, typesetting_units) cached from the first pass so
        # the second pass below can estimate real rendered heights without
        # re-parsing every paragraph's font/character data.
        paragraph_context: list[tuple] = []
        self._estimated_heights: dict[int, float] = {}

        # Document-specific body-text font-size baseline for
        # _is_prominent_title, so the "is this a big display heading" cut
        # scales with this document's own text instead of an absolute point
        # size tuned against one particular font choice.
        body_font_sizes = [
            p.pdf_style.font_size
            for page in document.page
            for p in page.pdf_paragraph
            if p.layout_label in ("text", "plain text", "paragraph_hybrid")
            and p.pdf_style
            and p.pdf_style.font_size
        ]
        self._body_font_size = (
            statistics.median(body_font_sizes) if body_font_sizes else 11.0
        )

        for page in document.page:
            pbar.advance()
            # 准备字体信息（复制自 render_page 的逻辑）
            fonts: dict[
                str | int,
                il_version_1.PdfFont | dict[str, il_version_1.PdfFont],
            ] = {f.font_id: f for f in page.pdf_font if f.font_id}
            page_fonts = {f.font_id: f for f in page.pdf_font if f.font_id}
            for k, v in self.font_mapper.fontid2font.items():
                fonts[k] = v
            for xobj in page.pdf_xobject:
                if xobj.xobj_id is not None:
                    fonts[xobj.xobj_id] = page_fonts.copy()
                    for font in xobj.pdf_font:
                        if (
                            xobj.xobj_id in fonts
                            and isinstance(fonts[xobj.xobj_id], dict)
                            and font.font_id
                        ):
                            fonts[xobj.xobj_id][font.font_id] = font

            # 处理每个段落
            page_scales: list[float] = []
            page_paragraphs: list[il_version_1.PdfParagraph] = []
            for paragraph in page.pdf_paragraph:
                all_paragraphs.append(paragraph)
                page_paragraphs.append(paragraph)
                unit_count = 0
                typesetting_units = []
                try:
                    typesetting_units = self.create_typesetting_units(paragraph, fonts)
                    unit_count = len(typesetting_units)
                    for unit in typesetting_units:
                        if unit.formular:
                            unit_count += len(unit.formular.pdf_character) - 1

                    # 如果所有单元都可以直接传递，则 scale = 1.0
                    if all(unit.can_passthrough for unit in typesetting_units):
                        paragraph.optimal_scale = 1.0
                    else:
                        # 获取最优缩放因子
                        optimal_scale = self._get_optimal_scale(
                            paragraph, page, typesetting_units
                        )
                        paragraph.optimal_scale = optimal_scale
                except Exception as e:
                    # 如果预处理出错，默认使用 1.0 缩放因子
                    logger.warning(f"预处理段落时出错：{e}")
                    paragraph.optimal_scale = 1.0

                if paragraph.optimal_scale is not None:
                    page_scales.extend([paragraph.optimal_scale] * unit_count)
                paragraph_context.append((paragraph, page, typesetting_units))

            # 获取缩放因子的众数 -- computed PER PAGE, not across the whole
            # document. A page with plenty of spare room (translation renders
            # shorter than the source) must not be forced down to whatever
            # scale the most cramped page elsewhere in the document needed --
            # that combination (small forced scale + a box sized for the
            # source's line count) is exactly what leaves large blank gaps
            # under each paragraph on otherwise-roomy pages.
            if page_scales:
                try:
                    modes = statistics.multimode(page_scales)
                    mode_scale = min(modes)
                except statistics.StatisticsError:
                    logger.warning(
                        "Could not find a mode for paragraph scales. Falling back to median."
                    )
                    mode_scale = statistics.median(page_scales)
                # Force all paragraphs on this page to use the exact same
                # scale to keep font size synchronized, while setting a floor
                # to prevent microscopic, unreadable text sizes. 0.85 (was
                # 0.8): a small bump that only ever affects pages already
                # being shrunk close to the floor -- a page whose mode is
                # already above 0.85 is completely unaffected, so this can't
                # make an already-fine page worse, only nudge up the
                # most-aggressively-shrunk ones a little.
                # Titles are excluded: the mode is computed across every unit
                # on the page, so it's dominated by ordinary body text --
                # forcing a big, bold heading to that same (usually much
                # smaller) scale is what made headings render noticeably
                # undersized relative to the source. A title keeps its own
                # individually-computed optimal_scale (from _get_optimal_scale
                # above), floored so it never shrinks as aggressively as the
                # 0.1 floor body/table text can hit.
                uniform_scale = max(mode_scale, 0.85)
                for paragraph in page_paragraphs:
                    if paragraph.optimal_scale is None:
                        continue
                    if self._is_prominent_title(paragraph):
                        paragraph.optimal_scale = max(paragraph.optimal_scale, 0.85)
                    else:
                        paragraph.optimal_scale = uniform_scale

        if not all_paragraphs:
            logger.error(
                "document_scales is empty, there seems no paragraph in this PDF"
            )

        # Estimate each paragraph's real rendered height at its final scale,
        # so render_page's row-shift (which runs next, before any paragraph
        # is actually typeset) can react to translation growth instead of
        # comparing against the original source-language box height. Without
        # this, rows are spaced using stale (too-short) heights and later
        # per-paragraph overflow -- which ordinary body paragraphs are
        # allowed to have, since their scale is floored at 0.8 instead of
        # shrinking further to guarantee fit -- lands on whatever the
        # row-shift assumed was empty space below.
        line_skip = 1.50 if self.is_cjk else 1.3
        for paragraph, page, typesetting_units in paragraph_context:
            if not typesetting_units or not paragraph.box or paragraph.optimal_scale is None:
                continue
            try:
                est_units, _ = self._layout_typesetting_units(
                    typesetting_units,
                    paragraph.box,
                    paragraph.optimal_scale,
                    line_skip,
                    paragraph,
                    page,
                    True,
                )
                if est_units:
                    lowest_y = min(u.y for u in est_units if u.y is not None)
                    needed_height = paragraph.box.y2 - lowest_y
                    # Always record the real estimated height, not just when
                    # it exceeds the source box (overflow) -- render_page's
                    # pull-up compaction pass needs the underflow case too
                    # (translated text needing FEWER lines than the source),
                    # otherwise it silently falls back to the full original
                    # height and never detects any slack to close.
                    self._estimated_heights[id(paragraph)] = needed_height
            except Exception:
                pass

    def _find_optimal_scale_and_layout(
        self,
        paragraph: il_version_1.PdfParagraph,
        page: il_version_1.Page,
        typesetting_units: list[TypesettingUnit],
        initial_scale: float = 1.0,
        use_english_line_break: bool = True,
        apply_layout: bool = False,
    ) -> tuple[float, list[TypesettingUnit] | None]:
        """查找最优缩放因子并可选择性地执行布局

        Args:
            paragraph: 段落对象
            page: 页面对象
            typesetting_units: 排版单元列表
            initial_scale: 初始缩放因子
            use_english_line_break: 是否使用英文换行规则
            apply_layout: 是否应用布局到 paragraph（True 时执行实际排版）

        Returns:
            tuple[float, list[TypesettingUnit] | None]: (最终缩放因子，排版后的单元列表或 None)
        """
        if not paragraph.box:
            return initial_scale, None

        box = paragraph.box
        scale = initial_scale
        line_skip = 1.50 if self.is_cjk else 1.3

        # Enforce minimum box height for title paragraphs based on font size and line skip to prevent unnecessary wraps
        max_font_size = paragraph.pdf_style.font_size if (paragraph.pdf_style and paragraph.pdf_style.font_size) else 10.0
        if typesetting_units:
            unit_sizes = [u.font_size for u in typesetting_units if u.font_size]
            if unit_sizes:
                max_font_size = max(unit_sizes)
        min_height = max(15.0, max_font_size * line_skip + 2.0)
        if self._is_prominent_title(paragraph) and (box.y2 - box.y) < min_height:
            box = Box(x=box.x, y=box.y2 - min_height, x2=box.x2, y2=box.y2)
            paragraph.box = box

        # NOTE: two prior attempts at widening rightward via
        # get_max_right_space applied to ANY paragraph whose text didn't fit
        # on one line -- both caused visible damage (dead gaps, then text
        # overlap) to unrelated ordinary body paragraphs that happened to
        # also hit this code path, not to the footnote/caption text it was
        # meant for. Scoping the attempt to ONLY caption/footnote paragraphs
        # (below) keeps the blast radius to the handful of short, isolated
        # lines this was actually meant to help -- they're rarely fighting
        # another paragraph for the same horizontal space the way body text
        # is, so get_max_right_space's collision check is far less likely to
        # go stale between the preprocess and render passes for them.
        # "abandon" is the layout model's label for marginal content excluded
        # from the normal reading flow -- footnotes, page numbers, running
        # headers (confirmed via debug logging: the actual footnote-marker
        # paragraph here is labeled 'abandon', not 'footnote').
        is_caption_or_footnote_for_widen = paragraph.layout_label and (
            "caption" in paragraph.layout_label
            or "footnote" in paragraph.layout_label
            or "abandon" in paragraph.layout_label
        )
        if is_caption_or_footnote_for_widen:
            try:
                single_line_width = sum(u.width for u in typesetting_units) * scale
                if single_line_width > (box.x2 - box.x):
                    max_x = self.get_max_right_space(box, page, paragraph) - 5
                    if max_x > box.x2 and (max_x - box.x) >= single_line_width:
                        box = Box(x=box.x, y=box.y, x2=max_x, y2=box.y2)
                        paragraph.box = box
            except Exception:
                pass

        # Pre-check layout at initial scale and expand box vertically if needed to prevent text truncation
        try:
            temp_units, temp_fit = self._layout_typesetting_units(
                typesetting_units,
                box,
                scale,
                line_skip,
                paragraph,
                page,
                use_english_line_break,
            )
            if not temp_fit and temp_units:
                lowest_y = min(u.box.y for u in temp_units if u.box)
                if lowest_y < box.y:
                    expanded_box = Box(x=box.x, y=lowest_y - 2.0, x2=box.x2, y2=box.y2)
                    box = expanded_box
                    paragraph.box = expanded_box
        except Exception:
            pass

        # Titles get a much higher floor than ordinary text/tables: a heading
        # rendered at 10% of its intended size to force an exact line-count
        # match with the (shorter) source is worse than a heading that's
        # merely 15% smaller than ideal but still clearly a heading.
        min_scale = 0.85 if self._is_prominent_title(paragraph) else 0.1
        expand_space_flag = 0
        final_typeset_units = None

        if apply_layout:
            try:
                # Check if it is a title or table cell
                is_inside_table = False
                if paragraph.box and hasattr(page, "page_layout"):
                    px = (paragraph.box.x + paragraph.box.x2) / 2.0
                    py = (paragraph.box.y + paragraph.box.y2) / 2.0
                    for layout in page.page_layout:
                        if layout.class_name == "table" and layout.box:
                            l_y1 = -layout.box.y2
                            l_y2 = -layout.box.y
                            if (layout.box.x - 2.0 <= px <= layout.box.x2 + 2.0 and
                                l_y1 - 2.0 <= py <= l_y2 + 2.0):
                                is_inside_table = True
                                break
                # NOTE: "table" in layout_label also matches "table_caption"/
                # "table_footnote" -- those are normal prose about the table,
                # not the table grid itself, and shouldn't be forced through
                # the strict must-fit-or-shrink-further loop below (that loop
                # is what crushes caption font size down to the 10% absolute
                # floor when a longer translation needs more lines than the
                # caption's original, English-sized box height allows).
                is_caption_or_footnote = paragraph.layout_label and (
                    "caption" in paragraph.layout_label
                    or "footnote" in paragraph.layout_label
                )
                is_title_or_table = (
                    not is_caption_or_footnote
                    and (
                        paragraph.layout_label in ["title", "table"]
                        or (paragraph.layout_label and ("table" in paragraph.layout_label or "header" in paragraph.layout_label))
                        or is_inside_table
                    )
                )
                if is_caption_or_footnote:
                    # Captions/footnotes can overflow their box (handled
                    # below via all_units_fit being ignored for them), so
                    # it's safe to bump them a bit above the document's
                    # shared uniform_scale for legibility instead of
                    # rendering at the same size bodies got scaled to.
                    scale = min(1.0, scale * 1.15)

                # Direct layout at the precomputed scale (initial_scale) to guarantee uniform size
                typeset_units, all_units_fit = self._layout_typesetting_units(
                    typesetting_units,
                    box,
                    scale,
                    line_skip,
                    paragraph,
                    page,
                    use_english_line_break,
                )
                # Ordinary body paragraphs normally take the early-return path
                # below unconditionally (see NOTE above the widen-eligibility
                # check: forcing every overflowing body paragraph through the
                # strict shrink/expand loop caused regressions elsewhere).
                # But an overflowing paragraph that's about to spill onto a
                # figure/image is worse than a slightly smaller font, so scope
                # the strict loop to that specific, narrow case too.
                needs_strict_fit = is_title_or_table
                if not all_units_fit and not needs_strict_fit:
                    needs_strict_fit = self._paragraph_risks_figure_overlap(box, page)
                if not needs_strict_fit or all_units_fit:
                    paragraph.scale = scale
                    paragraph.pdf_paragraph_composition = []
                    for unit in typeset_units:
                        chars, curves, forms = unit.render()
                        for char in chars:
                            paragraph.pdf_paragraph_composition.append(
                                PdfParagraphComposition(pdf_character=char),
                            )
                        for curve in curves:
                            page.pdf_curve.append(curve)
                        for form in forms:
                            page.pdf_form.append(form)
                    return scale, typeset_units
            except Exception as e:
                logger.warning(f"Failed to apply precomputed scale directly, falling back to loop search: {e}")

        while scale >= min_scale:
            try:
                # 尝试布局排版单元
                typeset_units, all_units_fit = self._layout_typesetting_units(
                    typesetting_units,
                    box,
                    scale,
                    line_skip,
                    paragraph,
                    page,
                    use_english_line_break,
                )

                # 如果所有单元都放得下
                if all_units_fit:
                    if apply_layout:
                        # 实际应用排版结果
                        paragraph.scale = scale
                        paragraph.pdf_paragraph_composition = []
                        for unit in typeset_units:
                            chars, curves, forms = unit.render()
                            for char in chars:
                                paragraph.pdf_paragraph_composition.append(
                                    PdfParagraphComposition(pdf_character=char),
                                )
                            for curve in curves:
                                page.pdf_curve.append(curve)
                            for form in forms:
                                page.pdf_form.append(form)
                        final_typeset_units = typeset_units
                    return scale, final_typeset_units
            except Exception:
                # 如果布局检查出错，继续尝试下一个缩放因子
                pass

            # 减小缩放因子
            if scale > 0.6:
                scale -= 0.05
            else:
                scale -= 0.1

            if scale < 0.95:
                space_expanded = False  # 标记是否成功扩展了空间

                if expand_space_flag == 0:
                    # 尝试向右扩展 (优先向右扩展，且在 scale 稍微减小时立即尝试)
                    try:
                        max_x = self.get_max_right_space(box, page, paragraph) - 5
                        if max_x > box.x2:
                            expanded_box = Box(x=box.x, y=box.y, x2=max_x, y2=box.y2)
                            box = expanded_box
                            paragraph.box = expanded_box
                            space_expanded = True
                    except Exception:
                        pass
                    expand_space_flag = 1

                    # 成功向右扩展后，重置 scale 到 initial_scale 重新开始，争取不缩放字体
                    if space_expanded:
                        scale = initial_scale
                        continue

                elif expand_space_flag == 1 and scale < 0.95:
                    # 尝试向下扩展 (作为备选方案，且只有在缩放比例较小 scale < 0.95 时才尝试)
                    try:
                        min_y = self.get_max_bottom_space(box, page) + 6 # 留出 6pt 安全边距，防止重叠
                        if min_y < box.y:
                            expanded_box = Box(x=box.x, y=min_y, x2=box.x2, y2=box.y2)
                            box = expanded_box
                            paragraph.box = expanded_box
                            space_expanded = True
                    except Exception:
                        pass
                    expand_space_flag = 2

                    # 成功向下扩展后，将 scale 重置到 0.90 重新开始，尽量使用较健康字号
                    if space_expanded:
                        scale = 0.90
                        continue


        # 如果仍然放不下，尝试去除英文换行限制
        if use_english_line_break:
            return self._find_optimal_scale_and_layout(
                paragraph,
                page,
                typesetting_units,
                initial_scale,
                use_english_line_break=False,
                apply_layout=apply_layout,
            )

        # 最后返回最小缩放因子
        if apply_layout and final_typeset_units is None:
            try:
                typeset_units, _ = self._layout_typesetting_units(
                    typesetting_units,
                    box,
                    min_scale,
                    line_skip,
                    paragraph,
                    page,
                    use_english_line_break,
                )
                paragraph.scale = min_scale
                paragraph.pdf_paragraph_composition = []
                for unit in typeset_units:
                    chars, curves, forms = unit.render()
                    for char in chars:
                        paragraph.pdf_paragraph_composition.append(
                            PdfParagraphComposition(pdf_character=char),
                        )
                    for curve in curves:
                        page.pdf_curve.append(curve)
                    for form in forms:
                        page.pdf_form.append(form)
                final_typeset_units = typeset_units
            except Exception as e:
                logger.error(f"Failed to apply fallback typesetting layout: {e}")
        return min_scale, final_typeset_units

    def _get_optimal_scale(
        self,
        paragraph: il_version_1.PdfParagraph,
        page: il_version_1.Page,
        typesetting_units: list[TypesettingUnit],
        use_english_line_break: bool = True,
    ) -> float:
        """获取段落的最优缩放因子，不执行实际排版"""
        scale, _ = self._find_optimal_scale_and_layout(
            paragraph,
            page,
            typesetting_units,
            1.0,
            use_english_line_break,
            apply_layout=False,
        )
        return scale

    def retypeset_with_precomputed_scale(
        self,
        paragraph: il_version_1.PdfParagraph,
        page: il_version_1.Page,
        typesetting_units: list[TypesettingUnit],
        precomputed_scale: float,
        use_english_line_break: bool = True,
    ):
        """使用预计算的缩放因子进行排版"""
        if not paragraph.box:
            return

        # 使用通用方法进行排版，传入预计算的缩放因子作为初始值
        self._find_optimal_scale_and_layout(
            paragraph,
            page,
            typesetting_units,
            precomputed_scale,
            use_english_line_break,
            apply_layout=True,
        )

    def typesetting_document(self, document: il_version_1.Document):
        # 原有的排版逻辑
        if self.translation_config.progress_monitor:
            with self.translation_config.progress_monitor.stage_start(
                self.stage_name,
                len(document.page) * 2,
            ) as pbar:
                # 预处理：获取所有段落的最优缩放因子
                self.preprocess_document(document, pbar)

                for page in document.page:
                    self.translation_config.raise_if_cancelled()
                    self.render_page(page)
                    pbar.advance()
        else:
            for page in document.page:
                self.translation_config.raise_if_cancelled()
                self.render_page(page)

    def render_page(self, page: il_version_1.Page):
        self._original_paragraph_boxes = {
            id(p): (p.box.x, p.box.y, p.box.x2, p.box.y2)
            for p in page.pdf_paragraph if p.box
        }
        fonts: dict[
            str | int,
            il_version_1.PdfFont | dict[str, il_version_1.PdfFont],
        ] = {f.font_id: f for f in page.pdf_font if f.font_id}
        page_fonts = {f.font_id: f for f in page.pdf_font if f.font_id}
        for k, v in self.font_mapper.fontid2font.items():
            fonts[k] = v
        for xobj in page.pdf_xobject:
            if xobj.xobj_id is not None:
                fonts[xobj.xobj_id] = page_fonts.copy()
                for font in xobj.pdf_font:
                    if font.font_id:
                        fonts[xobj.xobj_id][font.font_id] = font
        if (
            page.page_number == 0
            and self.translation_config.watermark_output_mode
            == WatermarkOutputMode.Watermarked
        ):
            self.add_watermark(page)
        try:
            page_height = page.cropbox.box.y2 - page.cropbox.box.y

            def _looks_rotated(p) -> bool:
                # A paragraph box far taller than it is wide is almost always
                # rotated/vertical text (e.g. a sidebar watermark running
                # top-to-bottom) rather than a real horizontal line of body
                # text -- a normal line can't fit in a ~20pt-wide column.
                # Left in the shift/grouping pool, such a box's *height*
                # (routinely 5-10x a real line) gets read as "a paragraph
                # this tall needs clearing", pushing ordinary rows down by
                # hundreds of points for a decorative margin element that
                # was never actually in their way.
                w = p.box.x2 - p.box.x
                h = p.box.y2 - p.box.y
                return w > 0 and h > 3 * w and h > 30
            valid_paras = sorted(
                [
                    p
                    for p in page.pdf_paragraph
                    if p.box
                    and all(c is not None for c in [p.box.x, p.box.y, p.box.x2, p.box.y2])
                    and not _looks_rotated(p)
                ],
                key=lambda p: p.box.y2,
                reverse=True
            )
            # 1. Group paragraphs into rows based on top Y coordinate proximity.
            # Tolerance scales with page height (roughly 3pt on a US-Letter/A4
            # page) instead of a fixed point value, so it stays meaningful on
            # much larger or smaller page sizes.
            # Only group into the same row if they are table cells or horizontally overlapping to prevent column cross-contamination
            row_tolerance = page_height * 0.004 if page_height > 0 else 3.0
            rows = []
            for p in valid_paras:
                matched_row = None
                for r in rows:
                    if abs(r[0].box.y2 - p.box.y2) < row_tolerance:
                        is_table_cell = (
                            (p.layout_label and "table" in p.layout_label)
                            or (r[0].layout_label and "table" in r[0].layout_label)
                        )
                        horiz_overlap = not (p.box.x2 < r[0].box.x or p.box.x > r[0].box.x2)
                        if is_table_cell or horiz_overlap:
                            matched_row = r
                            break
                if matched_row is not None:
                    matched_row.append(p)
                else:
                    rows.append([p])

            # True footers (page number / site URL badge) are fixed page
            # furniture, not flowing content -- computed up front so
            # push-down below can leave these rows exactly where they
            # are, instead of dragging them down whenever content above
            # overflows (confirmed: the page-number circle is a raw
            # pdf_curve that never moves, so pushing its paragraph away
            # visually detaches the "02" from its own badge -- the
            # original, long-standing "footer gets dragged down" bug from
            # earlier in this project, which got more visible once body
            # text was allowed to run at full size and needs more room).
            page_width = page.cropbox.box.x2 - page.cropbox.box.x

            def _is_true_footer(p) -> bool:
                if not p.layout_label or "abandon" not in p.layout_label:
                    return False
                fw = p.box.x2 - p.box.x
                fh = p.box.y2 - p.box.y
                return (
                    fh <= 15.0
                    # Real body paragraphs run ~85-90% of the column
                    # width; a footer badge (page number + short site/
                    # booklet title) sits well under that. A flat 200pt
                    # cap was too tight -- confirmed via debug dump that
                    # this same footer paragraph varies between ~150 and
                    # ~232pt wide across otherwise-identical runs
                    # (translation-dependent merging of the page-number
                    # and title runs into one paragraph), so a threshold
                    # sitting right at 200 flips unpredictably. 65% of
                    # page width comfortably covers that variance while
                    # staying well under real body-paragraph width.
                    and fw <= page_width * 0.65
                    and p.box.y2 <= page_height * 0.1
                )

            footers = {id(p) for p in valid_paras if _is_true_footer(p)}

            # 2. Sweep rows top-to-bottom and shift them downwards to resolve overlaps
            estimated_heights = getattr(self, "_estimated_heights", {})
            for k in range(1, len(rows)):
                if all(id(p) in footers for p in rows[k]):
                    continue
                max_shift = 0.0
                for p_lower in rows[k]:
                    for j in range(k):
                        for p_upper in rows[j]:
                            # Horizontal overlap check
                            if not (p_lower.box.x2 < p_upper.box.x or p_lower.box.x > p_upper.box.x2):
                                # Vertical overlap check. Use the estimated
                                # post-translation height when it's taller
                                # than the original box (see
                                # preprocess_document) so this doesn't keep
                                # spacing rows using stale source-language
                                # heights.
                                upper_height = estimated_heights.get(
                                    id(p_upper), p_upper.box.y2 - p_upper.box.y
                                )
                                upper_effective_bottom = p_upper.box.y2 - upper_height
                                if upper_height >= 36:
                                    required_gap = 4.0
                                elif self._is_plain_body_paragraph(
                                    p_upper
                                ) and self._is_plain_body_paragraph(p_lower):
                                    # 1.5pt was thinner than the real gap
                                    # between the estimated and
                                    # actually-rendered line position on
                                    # dense multi-bullet layouts -- a
                                    # consistent ~2-3pt overlap between a
                                    # wrapped bullet's last line and the next
                                    # bullet's first line. Only widen it
                                    # between two confirmed plain-text
                                    # paragraphs -- tables/formulas can sit
                                    # partially outside their own detected
                                    # layout region, so this must not fire
                                    # just because both happen to be short.
                                    required_gap = 4.0
                                else:
                                    required_gap = 1.5
                                if p_lower.box.y2 + required_gap > upper_effective_bottom:
                                    shift = (p_lower.box.y2 + required_gap) - upper_effective_bottom
                                    if shift > max_shift:
                                        max_shift = shift
                if max_shift > 0.0:
                    # Shift all paragraphs in the current row by max_shift
                    for p in rows[k]:
                        p.box.y -= max_shift
                        p.box.y2 -= max_shift

            # 3. Compact: pull a row UP when the row(s) above it rendered
            # shorter than their original (source-language) box -- e.g. a
            # translation that needed fewer lines at the page's font scale.
            # Without this, each paragraph keeps the source's box position/
            # height regardless of how much of it the translated text
            # actually fills, leaving a visible dead gap before the next
            # paragraph starts. Only pulls a row up against a row it
            # actually overlaps horizontally (same reference the push-down
            # pass above uses) -- a row with no such reference (e.g. the
            # first row, or a column with nothing above it) is left in place
            # rather than drifting toward the top of the page.
            for k in range(1, len(rows)):
                min_pullup = None
                for p_lower in rows[k]:
                    for j in range(k):
                        for p_upper in rows[j]:
                            if not (
                                p_lower.box.x2 < p_upper.box.x
                                or p_lower.box.x > p_upper.box.x2
                            ):
                                upper_height = estimated_heights.get(
                                    id(p_upper), p_upper.box.y2 - p_upper.box.y
                                )
                                upper_effective_bottom = (
                                    p_upper.box.y2 - upper_height
                                )
                                # Same gap rule as the push-down pass above.
                                if upper_height >= 36:
                                    required_gap = 4.0
                                elif self._is_plain_body_paragraph(
                                    p_upper
                                ) and self._is_plain_body_paragraph(p_lower):
                                    required_gap = 4.0
                                else:
                                    required_gap = 1.5
                                slack = (
                                    p_lower.box.y2 - required_gap
                                ) - upper_effective_bottom
                                if min_pullup is None or slack < min_pullup:
                                    min_pullup = slack
                if min_pullup is not None and min_pullup > 0.0:
                    for p in rows[k]:
                        p.box.y += min_pullup
                        p.box.y2 += min_pullup

            # 4. Final safety clamp: keep flowing content clear of true
            # page-furniture footers -- 'footers'/'_is_true_footer' are
            # computed above, before step 2, so push-down can already
            # leave these rows untouched. Only the one lowest overlapping
            # paragraph is nudged, capped to the gap against the row
            # above it, so this can't cascade into the multi-paragraph
            # pile-up regressions from earlier attempts.
            # A footer badge is often a decorative shape (e.g. a filled
            # circle around a page number) drawn as a raw pdf_curve, not
            # part of any paragraph's text box -- so the paragraph's own
            # box can understate how far up the visible badge actually
            # extends (confirmed via drawing dump: a circle reaching
            # ~7pt above its page-number text was still letting content
            # sit "clear" by text-bbox alone while visibly cutting through
            # the badge). Extend each footer's effective top edge to cover
            # any such shape sitting near it.
            footer_top = {}
            for f in valid_paras:
                if id(f) not in footers:
                    continue
                top = f.box.y2
                for c in page.pdf_curve:
                    if not c.box:
                        continue
                    if c.box.x2 < f.box.x - 5.0 or c.box.x > f.box.x2 + 5.0:
                        continue
                    if c.box.y2 <= page_height * 0.15 and c.box.y2 > top:
                        top = c.box.y2
                footer_top[id(f)] = top
            if footers:
                for k, row in enumerate(rows):
                    for p in row:
                        if id(p) in footers:
                            continue
                        if len(p.unicode or "") < 4 or (p.box.x2 - p.box.x) < 20.0:
                            continue
                        for f in valid_paras:
                            if id(f) not in footers:
                                continue
                            if p.box.x2 < f.box.x or p.box.x > f.box.x2:
                                continue
                            f_top = footer_top[id(f)]
                            # Use p's real estimated bottom, not its
                            # nominal box.y -- a paragraph that renders
                            # taller than its box (e.g. a bigger font
                            # needing an extra line) overflows downward
                            # from the box's top, so the nominal box.y
                            # understates how far down the actual text
                            # reaches. Confirmed visually: raising the
                            # translated font size made this exact
                            # paragraph wrap to 2 lines, and the clamp
                            # (computed off nominal box.y) left its real
                            # second line still crossing the footer badge.
                            p_height = estimated_heights.get(
                                id(p), p.box.y2 - p.box.y
                            )
                            p_real_bottom = p.box.y2 - p_height
                            if p_real_bottom < f_top:
                                cap = (f_top - p_real_bottom) + 2.0
                                for j in range(k - 1, -1, -1):
                                    found_real_row = False
                                    for p_upper in rows[j]:
                                        if id(p_upper) in footers:
                                            continue
                                        if len(p_upper.unicode or "") < 4 or (
                                            p_upper.box.x2 - p_upper.box.x
                                        ) < 20.0:
                                            # Stray glyph fragment (e.g. a
                                            # single leftover character of a
                                            # rotated watermark) -- not real
                                            # content to leave a gap against.
                                            continue
                                        if not (
                                            p.box.x2 < p_upper.box.x
                                            or p.box.x > p_upper.box.x2
                                        ):
                                            found_real_row = True
                                            avail = (p_upper.box.y - p.box.y2) - 2.0
                                            if avail < cap:
                                                cap = avail
                                    if found_real_row:
                                        break
                                shift = max(0.0, cap)
                                if shift > 0.0:
                                    p.box.y += shift
                                    p.box.y2 += shift
        except Exception as e:
            logger.warning(
                f"Failed to adjust paragraph positions on page {page.page_number}: {e}"
            )
        # 开始实际的渲染过程
        for paragraph in page.pdf_paragraph:
            self.render_paragraph(paragraph, page, fonts)

    def add_watermark(self, page: il_version_1.Page):
        page_width = page.cropbox.box.x2 - page.cropbox.box.x
        page_height = page.cropbox.box.y2 - page.cropbox.box.y
        style = il_version_1.PdfStyle(
            font_id="base",
            font_size=6,
            graphic_state=il_version_1.GraphicState(),
        )
        text = f"本文档由 funstory.ai 的开源 PDF 翻译库 BabelDOC {WATERMARK_VERSION} (https://github.com/funstory-ai/BabelDOC) 翻译，本仓库正在积极的建设当中，欢迎 star 和关注。"
        if self.translation_config.debug:
            text += "\n 当前为 DEBUG 模式，将显示更多辅助信息。请注意，部分框的位置对应原文，但在译文中可能不正确。"
        page.pdf_paragraph.append(
            il_version_1.PdfParagraph(
                first_line_indent=False,
                box=il_version_1.Box(
                    x=page.cropbox.box.x + page_width * 0.05,
                    y=page.cropbox.box.y,
                    x2=page.cropbox.box.x2,
                    y2=page.cropbox.box.y2 - page_height * 0.05,
                ),
                vertical=False,
                pdf_style=style,
                pdf_paragraph_composition=[
                    il_version_1.PdfParagraphComposition(
                        pdf_same_style_unicode_characters=il_version_1.PdfSameStyleUnicodeCharacters(
                            unicode=text,
                            pdf_style=style,
                        ),
                    ),
                ],
                xobj_id=-1,
            ),
        )

    def render_paragraph(
        self,
        paragraph: il_version_1.PdfParagraph,
        page: il_version_1.Page,
        fonts: dict[
            str | int,
            il_version_1.PdfFont | dict[str, il_version_1.PdfFont],
        ],
    ):
        if paragraph.unicode and ("References" in paragraph.unicode or "Tài liệu" in paragraph.unicode or "TÀI LIỆU" in paragraph.unicode or "Dich] References" in paragraph.unicode):
            logger.info(f"DEBUG REF: box={paragraph.box}, optimal_scale={paragraph.optimal_scale}, unicode={repr(paragraph.unicode)}")
        typesetting_units = self.create_typesetting_units(paragraph, fonts)
        # Check if the paragraph was shifted (coordinates changed due to overlaps/alignment)
        is_shifted = False
        orig = None
        if paragraph.box and id(paragraph) in getattr(self, "_original_paragraph_boxes", {}):
            orig = self._original_paragraph_boxes[id(paragraph)]
            curr = (paragraph.box.x, paragraph.box.y, paragraph.box.x2, paragraph.box.y2)
            if curr != orig:
                is_shifted = True

        # 如果所有单元都可以直接传递（未被翻译的文本，如表格数字、公式）
        if all(unit.can_passthrough for unit in typesetting_units):
            # 如果发生了位置偏移，我们直接在原字符/公式对象上应用平移，从而避免强制重新排版导致的换行和重叠问题
            if is_shifted and orig is not None:
                dx = paragraph.box.x - orig[0]
                dy = paragraph.box.y - orig[1]
                for unit in typesetting_units:
                    if unit.char:
                        char = unit.char
                        if char.box:
                            char.box.x += dx
                            char.box.x2 += dx
                            char.box.y += dy
                            char.box.y2 += dy
                        if char.visual_bbox and char.visual_bbox.box:
                            char.visual_bbox.box.x += dx
                            char.visual_bbox.box.x2 += dx
                            char.visual_bbox.box.y += dy
                            char.visual_bbox.box.y2 += dy
                    if unit.formular:
                        form = unit.formular
                        if form.box:
                            form.box.x += dx
                            form.box.x2 += dx
                            form.box.y += dy
                            form.box.y2 += dy
                        if form.pdf_character:
                            for char in form.pdf_character:
                                if char.box:
                                    char.box.x += dx
                                    char.box.x2 += dx
                                    char.box.y += dy
                                    char.box.y2 += dy
                                if char.visual_bbox and char.visual_bbox.box:
                                    char.visual_bbox.box.x += dx
                                    char.visual_bbox.box.x2 += dx
                                    char.visual_bbox.box.y += dy
                                    char.visual_bbox.box.y2 += dy

            paragraph.scale = 1.0
            paragraph.pdf_paragraph_composition = self.create_passthrough_composition(
                typesetting_units,
            )
        else:
            # 使用预计算的缩放因子进行重排版
            precomputed_scale = (
                paragraph.optimal_scale if paragraph.optimal_scale is not None else 1.0
            )

            # 如果有单元无法直接传递，则进行重排版
            paragraph.pdf_paragraph_composition = []
            self.retypeset_with_precomputed_scale(
                paragraph, page, typesetting_units, precomputed_scale
            )

            # 重排版后，重新设置段落各字符的 render order
            self._update_paragraph_render_order(paragraph)

    def _get_width_before_next_break_point(
        self, typesetting_units: list[TypesettingUnit], scale: float
    ) -> float:
        if not typesetting_units:
            return 0
        if typesetting_units[0].can_break_line:
            return 0

        total_width = 0
        for unit in typesetting_units:
            if unit.can_break_line:
                return total_width * scale
            total_width += unit.width
        return total_width * scale

    def _layout_typesetting_units(
        self,
        typesetting_units: list[TypesettingUnit],
        box: Box,
        scale: float,
        line_skip: float,
        paragraph: il_version_1.PdfParagraph,
        page,
        use_english_line_break: bool = True,
    ) -> tuple[list[TypesettingUnit], bool]:
        """布局排版单元。

        Args:
            typesetting_units: 要布局的排版单元列表
            box: 布局边界框
            scale: 缩放因子

        Returns:
            tuple[list[TypesettingUnit], bool]: (已布局的排版单元列表，是否所有单元都放得下)
        """
        # 计算字号众数
        font_sizes = []
        for unit in typesetting_units:
            if unit.font_size:
                font_sizes.append(unit.font_size)
            if unit.char and unit.char.pdf_style and unit.char.pdf_style.font_size:
                font_sizes.append(unit.char.pdf_style.font_size)
        if not font_sizes:
            font_size = paragraph.pdf_style.font_size if (paragraph.pdf_style and paragraph.pdf_style.font_size) else 10.0
        else:
            font_sizes.sort()
            try:
                font_size = statistics.mode(font_sizes)
            except statistics.StatisticsError:
                font_size = font_sizes[0]

        space_width = (
            self.font_mapper.base_font.char_lengths("你", font_size * scale)[0] * 0.5
        )

        # 计算行高（使用众数）
        unit_heights = (
            [unit.height for unit in typesetting_units] if typesetting_units else []
        )
        if not unit_heights:
            avg_height = 0
        elif len(unit_heights) == 1:
            avg_height = unit_heights[0] * scale
        else:
            try:
                avg_height = statistics.mode(unit_heights) * scale
            except statistics.StatisticsError:
                # 如果没有众数（所有值都出现相同次数），则使用平均值
                avg_height = sum(unit_heights) / len(unit_heights) * scale

        # 初始化位置为右上角，并减去一个平均行高
        current_x = box.x
        current_y = box.y2 - avg_height
        box = copy.deepcopy(box)
        # box.y -= avg_height * (line_spacing - 1.01) # line_spacing 已被替换为 line_skip
        line_height = 0
        current_line_heights = []  # 存储当前行所有元素的高度

        # 存储已排版的单元
        typeset_units = []
        all_units_fit = True
        last_unit: TypesettingUnit | None = None
        line_ys = [current_y]
        if paragraph.first_line_indent:
            current_x += space_width * 4
        # 遍历所有排版单元
        for i, unit in enumerate(typesetting_units):
            # Force line break on newline character
            if unit.try_get_unicode() == '\n':
                current_x = box.x
                if current_line_heights:
                    max_height = max(current_line_heights)
                    mode_height = statistics.mode(current_line_heights)
                    current_y -= max(mode_height * line_skip, max_height * 1.05)
                else:
                    current_y -= avg_height * line_skip
                line_ys.append(current_y)
                line_height = 0.0
                current_line_heights = []
                continue

            # 计算当前单元在当前缩放下的尺寸
            unit_width = unit.width * scale
            unit_height = unit.height * scale

            # 跳过行首的空格
            if current_x == box.x and unit.is_space:
                continue

            if (
                last_unit  # 有上一个单元
                and last_unit.is_cjk_char ^ unit.is_cjk_char  # 中英文交界处
                and (
                    last_unit.box
                    and last_unit.box.y
                    and current_y - 0.1
                    <= last_unit.box.y2
                    <= current_y + line_height + 0.1
                )  # 在同一行，且有垂直重叠
                and not last_unit.mixed_character_blacklist  # 不是混排空格黑名单字符
                and not unit.mixed_character_blacklist  # 同上
                and current_x > box.x  # 不是行首
                and unit.try_get_unicode() != " "  # 不是空格
                and last_unit.try_get_unicode() != " "  # 不是空格
                and last_unit.try_get_unicode()
                not in [
                    "。",
                    "！",
                    "？",
                    "；",
                    "：",
                    "，",
                ]
            ):
                current_x += space_width * 0.5
            if use_english_line_break:
                width_before_next_break_point = self._get_width_before_next_break_point(
                    typesetting_units[i:], scale
                )
            else:
                width_before_next_break_point = 0

            # 如果当前行放不下这个元素，且不是行首，则换行
            if not unit.is_hung_punctuation and current_x > box.x and (
                (current_x + unit_width > box.x2)
                or (
                    use_english_line_break
                    and current_x + unit_width + width_before_next_break_point > box.x2
                )
                or (
                    unit.is_cannot_appear_in_line_end_punctuation
                    and current_x + unit_width * 2 > box.x2
                )
            ):
                # 换行
                current_x = box.x
                if not current_line_heights:
                    return [], False
                max_height = max(current_line_heights)
                mode_height = statistics.mode(current_line_heights)

                current_y -= max(mode_height * line_skip, max_height * 1.05)
                line_ys.append(current_y)
                line_height = 0.0
                current_line_heights = []  # 清空当前行高度列表

                # 检查是否超出底部边界
                # if current_y - unit_height < box.y:
                if current_y < box.y:
                    all_units_fit = False
                    # 这里不要 break，继续排版剩余内容

                if unit.is_space:
                    line_height = max(line_height, unit_height)
                    current_x += unit_width
                    continue

            # 放置当前单元
            relocated_unit = unit.relocate(current_x, current_y, scale)
            typeset_units.append(relocated_unit)

            # 添加当前单元的高度到当前行高度列表
            if not unit.is_space:
                current_line_heights.append(unit_height)

            prev_x = current_x
            # 更新 x 坐标
            current_x = relocated_unit.box.x2
            if prev_x > current_x:
                logger.warning(f"坐标回绕！！！TypesettingUnit: {unit.box}, ")

            last_unit = relocated_unit

        # Get original line count based on vertical Y coordinates of original characters
        orig_y_coords = set()
        for comp in paragraph.pdf_paragraph_composition:
            if comp.pdf_character and comp.pdf_character.box:
                orig_y_coords.add(round(comp.pdf_character.box.y, 1))
        orig_line_count = len(orig_y_coords) if orig_y_coords else 1

        # Check if the paragraph box falls inside a table layout region on the page
        is_table_layout = False
        if paragraph.box and hasattr(page, "page_layout"):
            px = (paragraph.box.x + paragraph.box.x2) / 2.0
            py = (paragraph.box.y + paragraph.box.y2) / 2.0
            for layout in page.page_layout:
                if layout.class_name == "table" and layout.box:
                    l_y1 = -layout.box.y2
                    l_y2 = -layout.box.y
                    if (layout.box.x - 2.0 <= px <= layout.box.x2 + 2.0 and
                        l_y1 - 2.0 <= py <= l_y2 + 2.0):
                        is_table_layout = True
                        break

        is_title_or_table = (
            paragraph.layout_label in ["title", "table"]
            or (paragraph.layout_label and ("table" in paragraph.layout_label or "header" in paragraph.layout_label))
            or is_table_layout
        )
        # Titles get one line of slack before being forced through the
        # strict shrink loop below -- a translated heading running one line
        # longer than the source is normal and expected, not something that
        # should shrink the font to force an artificial line-count match.
        # Tables keep zero tolerance since cell dimensions are meaningful.
        line_tolerance = 1 if self._is_prominent_title(paragraph) else 0
        if is_title_or_table and len(line_ys) > orig_line_count + line_tolerance:
            all_units_fit = False

        return typeset_units, all_units_fit

    def create_typesetting_units(
        self,
        paragraph: il_version_1.PdfParagraph,
        fonts: dict[str, il_version_1.PdfFont],
    ) -> list[TypesettingUnit]:
        if not paragraph.pdf_paragraph_composition:
            return []
        result = []

        @cache
        def get_font(font_id: str, xobj_id: int | None):
            if xobj_id in fonts:
                font = fonts[xobj_id][font_id]
            else:
                font = fonts[font_id]
            return font

        prev_was_line = False
        for composition in paragraph.pdf_paragraph_composition:
            if composition is None:
                continue
            if composition.pdf_line:
                if prev_was_line:
                    first_char = composition.pdf_line.pdf_character[0] if composition.pdf_line.pdf_character else None
                    if first_char:
                        style = first_char.pdf_style if first_char.pdf_style else paragraph.pdf_style
                        font_size = max(4.0, (style.font_size if (style and style.font_size) else 10.0) - 2.0)
                        font = get_font(style.font_id, paragraph.xobj_id) if (style and style.font_id) else None
                        result.append(
                            TypesettingUnit(
                                unicode='\n',
                                font=font,
                                font_size=font_size,
                                style=style,
                                xobj_id=paragraph.xobj_id or 0,
                            )
                        )
                result.extend(
                    [
                        TypesettingUnit(char=char)
                        for char in composition.pdf_line.pdf_character
                    ],
                )
                prev_was_line = True
                continue

            prev_was_line = False

            if composition.pdf_character:
                result.append(
                    TypesettingUnit(
                        char=composition.pdf_character,
                        debug_info=paragraph.debug_info,
                    ),
                )
            elif composition.pdf_same_style_characters:
                result.extend(
                    [
                        TypesettingUnit(char=char)
                        for char in composition.pdf_same_style_characters.pdf_character
                    ],
                )
            elif composition.pdf_same_style_unicode_characters:
                style = composition.pdf_same_style_unicode_characters.pdf_style
                if style is None:
                    logger.warning(
                        f"Style is None. "
                        f"Composition: {composition}. "
                        f"Paragraph: {paragraph}. ",
                    )
                    continue
                font_id = style.font_id
                if font_id is None:
                    logger.warning(
                        f"Font ID is None. "
                        f"Composition: {composition}. "
                        f"Paragraph: {paragraph}. ",
                    )
                    continue
                font = get_font(font_id, paragraph.xobj_id)
                if composition.pdf_same_style_unicode_characters.unicode:
                    result.extend(
                        [
                            TypesettingUnit(
                                unicode=char_unicode,
                                font=self.font_mapper.map(
                                    font,
                                    char_unicode,
                                ),
                                original_font=font,
                                # NOTE (investigated, not applied): this is
                                # `style.font_size - 2.0`, an undocumented
                                # flat 2pt cut on every translated
                                # character (added in db81bb0, no stated
                                # reason). Confirmed root cause of
                                # translated text looking smaller than the
                                # source. Removing it is NOT safe as a
                                # standalone change though: on dense pages
                                # (academic papers with tables/formulas/
                                # footnotes, 2-column resumes) some
                                # paragraphs then need 2-3x their original
                                # box height, e.g. one confirmed case
                                # needing 166.9pt of extra room with only
                                # a few points of real slack above it --
                                # far more than any local row-nudge can
                                # supply, so it collides with a footnote
                                # sitting in its path. Fixing that needs
                                # genuine page-level reflow (shrink/move
                                # other content to make room), not a
                                # per-case patch like the footer fixes
                                # above -- out of scope for a same-night
                                # change. Left at -2.0 until that redesign
                                # happens.
                                font_size=max(4.0, style.font_size - 2.0),
                                style=style,
                                xobj_id=paragraph.xobj_id,
                                debug_info=composition.pdf_same_style_unicode_characters.debug_info
                                or False,
                            )
                            for char_unicode in composition.pdf_same_style_unicode_characters.unicode
                            if char_unicode not in ("\n",)
                        ],
                    )
            elif composition.pdf_formula:
                result.extend([TypesettingUnit(formular=composition.pdf_formula)])
            else:
                logger.error(
                    f"Unknown composition type. "
                    f"Composition: {composition}. "
                    f"Paragraph: {paragraph}. ",
                )
                continue
        result = list(
            filter(
                lambda x: x.unicode is None or x.font is not None,
                result,
            ),
        )

        if any(x.width < 0 for x in result):
            logger.warning("有排版单元宽度小于 0，请检查字体映射是否正确。")
        return result

    def create_passthrough_composition(
        self,
        typesetting_units: list[TypesettingUnit],
    ) -> list[PdfParagraphComposition]:
        """从排版单元创建直接传递的段落组合。

        Args:
            typesetting_units: 排版单元列表

        Returns:
            段落组合列表
        """
        composition = []
        for unit in typesetting_units:
            if unit.formular:
                # 对于公式单元，直接创建包含完整公式的组合
                composition.append(PdfParagraphComposition(pdf_formula=unit.formular))
            else:
                # 对于字符单元，使用原有逻辑
                chars, curves, forms = unit.passthrough()
                composition.extend(
                    [PdfParagraphComposition(pdf_character=char) for char in chars],
                )
        return composition

    def _paragraph_risks_figure_overlap(self, box: Box, page) -> bool:
        """True if a figure/image sits close enough below or to the right of
        `box` that an unchecked overflow (the fast path ordinary paragraphs
        normally take) would visibly land on it. Deliberately generous -- a
        false positive just routes the paragraph through the strict
        shrink/expand loop instead of the fast path, which is not itself a
        regression risk (that loop is what titles/tables already use)."""
        lookahead = 200.0  # pt
        for figure in page.pdf_figure:
            if (
                figure.box.y2 < box.y
                and figure.box.y2 > box.y - lookahead
                and not (figure.box.x >= box.x2 or figure.box.x2 <= box.x)
            ):
                return True
            if (
                figure.box.x > box.x2
                and figure.box.x < box.x2 + lookahead
                and not (figure.box.y >= box.y2 or figure.box.y2 <= box.y)
            ):
                return True
        # The active pipeline files real images as PdfForm(form_type="image")
        # in page.pdf_form -- pdf_figure above is only ever populated by the
        # unused legacy pdfminer converter, so it's always empty in practice.
        for form in page.pdf_form:
            if form.form_type != "image" or not form.box:
                continue
            if (
                form.box.y2 < box.y
                and form.box.y2 > box.y - lookahead
                and not (form.box.x >= box.x2 or form.box.x2 <= box.x)
            ):
                return True
            if (
                form.box.x > box.x2
                and form.box.x < box.x2 + lookahead
                and not (form.box.y >= box.y2 or form.box.y2 <= box.y)
            ):
                return True
        if hasattr(page, "page_layout"):
            for layout in page.page_layout:
                if not (layout.box and layout.class_name in ("figure", "image")):
                    continue
                l_y1 = -layout.box.y2
                l_y2 = -layout.box.y
                if (
                    l_y2 < box.y
                    and l_y2 > box.y - lookahead
                    and not (layout.box.x >= box.x2 or layout.box.x2 <= box.x)
                ):
                    return True
                if (
                    layout.box.x > box.x2
                    and layout.box.x < box.x2 + lookahead
                    and not (l_y1 >= box.y2 or l_y2 <= box.y)
                ):
                    return True
        return False

    def get_max_right_space(self, current_box: Box, page, paragraph=None) -> float:
        """获取段落右侧最大可用空间

        Args:
            current_box: 当前段落的边界框
            page: 当前页面
            paragraph: 当前优化的段落，用于排除自身的字符

        Returns:
            可以扩展到的最大 x 坐标
        """
        # 获取页面的裁剪框作为初始最大限制
        max_x = page.cropbox.box.x2 * 0.9

        # 收集需要忽略的属于当前段落本身的字符ID
        skip_char_ids = set()
        if paragraph is not None:
            for comp in paragraph.pdf_paragraph_composition:
                if comp.pdf_character:
                    skip_char_ids.add(id(comp.pdf_character))
                elif comp.pdf_line:
                    for char in comp.pdf_line.pdf_character:
                        skip_char_ids.add(id(char))
                elif comp.pdf_same_style_characters:
                    for char in comp.pdf_same_style_characters.pdf_character:
                        skip_char_ids.add(id(char))
                elif comp.pdf_formula and comp.pdf_formula.pdf_character:
                    for char in comp.pdf_formula.pdf_character:
                        skip_char_ids.add(id(char))

        # 检查所有可能的阻挡元素
        for para in page.pdf_paragraph:
            if para == paragraph or para.box == current_box or para.box is None:  # 跳过当前段落
                continue
            # 只考虑在当前段落右侧且有垂直重叠的元素
            if para.box.x > current_box.x and not (
                para.box.y >= current_box.y2 or para.box.y2 <= current_box.y
            ):
                max_x = min(max_x, para.box.x)
        for char in page.pdf_character:
            if id(char) in skip_char_ids:
                continue
            if char.box.x > current_box.x and not (
                char.box.y >= current_box.y2 or char.box.y2 <= current_box.y
            ):
                max_x = min(max_x, char.box.x)
        # 检查图形
        for figure in page.pdf_figure:
            if figure.box.x > current_box.x and not (
                figure.box.y >= current_box.y2 or figure.box.y2 <= current_box.y
            ):
                max_x = min(max_x, figure.box.x)
        # page.pdf_figure is only ever populated by the legacy pdfminer-based
        # converter (backend/babeldoc/format/pdf/converter.py), which the
        # active pipeline no longer uses. The current parser
        # (new_parser/sinks/legacy_ir.py: emit_native_image_xobject) files
        # every image as a PdfForm with form_type="image" in page.pdf_form
        # instead -- so pdf_figure is always empty in practice and this is
        # the list that actually has real image boxes.
        for form in page.pdf_form:
            if form.form_type != "image" or not form.box:
                continue
            if form.box.x > current_box.x and not (
                form.box.y >= current_box.y2 or form.box.y2 <= current_box.y
            ):
                max_x = min(max_x, form.box.x)
        # The layout detection model *also* independently labels some regions
        # class_name "figure"/"image" in page.page_layout -- worth checking
        # too since it occasionally catches something the XObject walk above
        # misses (or vice versa; the two are unreliable in different ways).
        # That list uses a top-down (image) Y axis, the mirror of
        # pdf_paragraph/pdf_figure/pdf_form's bottom-up PDF Y axis, hence the
        # negation below (same convention already used for the "table" check
        # earlier in this file).
        if hasattr(page, "page_layout"):
            for layout in page.page_layout:
                if layout.box and layout.class_name in ("figure", "image"):
                    l_y1 = -layout.box.y2
                    l_y2 = -layout.box.y
                    if layout.box.x > current_box.x and not (
                        l_y1 >= current_box.y2 or l_y2 <= current_box.y
                    ):
                        max_x = min(max_x, layout.box.x)

        return max_x

    def get_max_bottom_space(self, current_box: Box, page: il_version_1.Page) -> float:
        """获取段落下方最大可用空间

        Args:
            current_box: 当前段落的边界框
            page: 当前页面

        Returns:
            可以扩展到的最小 y 坐标
        """
        # 获取页面的裁剪框作为初始最小限制
        min_y = page.cropbox.box.y * 1.1

        # 检查所有可能的阻挡元素
        for para in page.pdf_paragraph:
            if para.box == current_box or para.box is None:  # 跳过当前段落
                continue
            # 只考虑在当前段落下方且有水平重叠的元素
            if para.box.y2 < current_box.y and not (
                para.box.x >= current_box.x2 or para.box.x2 <= current_box.x
            ):
                min_y = max(min_y, para.box.y2)
        for char in page.pdf_character:
            if char.box.y2 < current_box.y and not (
                char.box.x >= current_box.x2 or char.box.x2 <= current_box.x
            ):
                min_y = max(min_y, char.box.y2)
        # 检查图形
        for figure in page.pdf_figure:
            if figure.box.y2 < current_box.y and not (
                figure.box.x >= current_box.x2 or figure.box.x2 <= current_box.x
            ):
                min_y = max(min_y, figure.box.y2)
        # See get_max_right_space for why the active pipeline files real
        # images under page.pdf_form (form_type == "image"), not pdf_figure.
        for form in page.pdf_form:
            if form.form_type != "image" or not form.box:
                continue
            if form.box.y2 < current_box.y and not (
                form.box.x >= current_box.x2 or form.box.x2 <= current_box.x
            ):
                min_y = max(min_y, form.box.y2)
        # See get_max_right_space for why the layout-model page_layout check
        # (Y axis negated -- top-down layout coords vs bottom-up PDF coords)
        # is also worth doing alongside the two checks above.
        if hasattr(page, "page_layout"):
            for layout in page.page_layout:
                if layout.box and layout.class_name in ("figure", "image"):
                    l_y2 = -layout.box.y
                    if l_y2 < current_box.y and not (
                        layout.box.x >= current_box.x2 or layout.box.x2 <= current_box.x
                    ):
                        min_y = max(min_y, l_y2)

        return min_y

    def _update_paragraph_render_order(self, paragraph: il_version_1.PdfParagraph):
        """
        重新设置段落各字符的 render order
        主 render order 等于 paragraph 的 renderorder，sub render order 从 1 开始自增
        """
        if not hasattr(paragraph, "render_order") or paragraph.render_order is None:
            return

        main_render_order = paragraph.render_order
        sub_render_order = 1

        # 遍历段落的所有组成部分
        for composition in paragraph.pdf_paragraph_composition:
            # 检查单个字符
            if composition.pdf_character:
                char = composition.pdf_character
                char.render_order = main_render_order
                char.sub_render_order = sub_render_order
                sub_render_order += 1
