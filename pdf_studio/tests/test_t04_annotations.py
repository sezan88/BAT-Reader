import base64
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import pymupdf
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.annotations as ann_mod
from core.annotations import AnnotationManager, HighlightAnnot, PenStrokeAnnot
from core.pdf_engine import EMBEDDED_ANNOT_NAME, PDFDocumentWrapper


class TestT04AnnotationsHardening(unittest.TestCase):
    def test_nan_and_infinity_rejected_on_load(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = os.path.join(td, "nan.pdf")
            d = pymupdf.open()
            d.new_page()
            payload = '[{"kind":"pen","id":"a1","page":0,"points":[[0,NaN],[10,10]],"color":"#ff0000","width":2}]'
            d.embfile_add(EMBEDDED_ANNOT_NAME, buffer_=payload.encode("utf-8"))
            d.save(p)
            d.close()
            w = PDFDocumentWrapper(p)
            self.assertIn(w._annotation_load_status, ("corrupted", "partial"))
            w.close()

    def test_5001_annotations_capped(self):
        mgr = AnnotationManager()
        items = [
            {"kind": "pen", "id": f"id{i}", "page": 0, "points": [[0, 0], [10, 10]], "color": "#ff0000", "width": 2}
            for i in range(5001)
        ]
        res = mgr.load_json_list(items)
        self.assertEqual(res["loaded"], 5000)
        self.assertEqual(res["rejected"], 1)

    def test_20001_pen_points_rejected(self):
        mgr = AnnotationManager()
        pts = [[i, i] for i in range(20001)]
        res = mgr.load_json_list([{"kind": "pen", "id": "p1", "page": 0, "points": pts, "color": "#ff0000", "width": 2}])
        self.assertEqual(res["loaded"], 0)
        self.assertEqual(res["rejected"], 1)

    def test_highlight_rect_len_3_rejected(self):
        mgr = AnnotationManager()
        res = mgr.load_json_list([{"kind": "highlight", "id": "h1", "page": 0, "rects": [[1, 2, 3]], "color": "#FFFF00", "opacity": 0.2}])
        self.assertEqual(res["loaded"], 0)
        self.assertEqual(res["rejected"], 1)

    def test_image_pixel_bomb_rejected(self):
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), (10, 20, 30)).save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        mgr = AnnotationManager()
        with patch.object(ann_mod, "MAX_IMAGE_PIXELS", 100):
            res = mgr.load_json_list([{"kind": "image", "id": "im1", "page": 0, "x": 0, "y": 0, "width": 20, "height": 20, "image_b64": b64}])
        self.assertEqual(res["loaded"], 0)
        self.assertEqual(res["rejected"], 1)

    def test_deeply_nested_json_corrupted_status(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = os.path.join(td, "deep.pdf")
            d = pymupdf.open()
            d.new_page()
            deep = "[" * 2000 + "0" + "]" * 2000
            d.embfile_add(EMBEDDED_ANNOT_NAME, buffer_=deep.encode("utf-8"))
            d.save(p)
            d.close()
            w = PDFDocumentWrapper(p)
            self.assertIn(w._annotation_load_status, ("corrupted", "partial"))
            w.close()

    def test_valid_round_trip(self):
        mgr = AnnotationManager()
        h = HighlightAnnot(page=0, rects=[(10, 10, 50, 20)], color="#FFFF99", opacity=0.2)
        p = PenStrokeAnnot(page=0, points=[(0, 0), (10, 10)], color="#FF0000", width=2.0)
        mgr.add(h)
        mgr.add(p)
        data = mgr.to_json_list()
        mgr2 = AnnotationManager()
        res = mgr2.load_json_list(data)
        self.assertEqual(res["loaded"], 2)
        self.assertEqual(res["rejected"], 0)


if __name__ == "__main__":
    unittest.main()
