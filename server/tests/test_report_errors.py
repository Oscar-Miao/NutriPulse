import os
import unittest
from unittest.mock import Mock, patch

from reportlab.pdfbase.ttfonts import TTFError

from app.application.analytics import report
from app.shared.errors import ApiError


class ReportFontErrorTest(unittest.TestCase):
    def test_unreadable_font_continues_to_existing_next_candidate(self):
        font = Mock()
        with patch.dict(os.environ, {"NUTRIPULSE_REPORT_FONT": "C:/private-folder/broken.ttf"}), \
                patch.object(report.Path, "is_file", return_value=True), \
                patch("reportlab.pdfbase.pdfmetrics.getRegisteredFontNames", return_value=[]), \
                patch("reportlab.pdfbase.ttfonts.TTFont",
                      side_effect=[TTFError("private-font-details"), font]), \
                patch("reportlab.pdfbase.pdfmetrics.registerFont") as register, \
                self.assertLogs("app.shared.observability", level="ERROR") as captured:
            self.assertEqual(report._registered_font(), report.FONT_NAME)
        register.assert_called_once_with(font)
        self.assertIn("TTFError", "\n".join(captured.output))
        self.assertNotIn("private-font-details", "\n".join(captured.output))
        self.assertNotIn("private-folder", "\n".join(captured.output))

    def test_no_usable_font_preserves_last_loading_error(self):
        cause = TTFError("private-font-details")
        with patch.object(report.Path, "is_file", return_value=True), \
                patch("reportlab.pdfbase.pdfmetrics.getRegisteredFontNames", return_value=[]), \
                patch("reportlab.pdfbase.ttfonts.TTFont", side_effect=cause), \
                self.assertLogs("app.shared.observability", level="ERROR"), \
                self.assertRaises(ApiError) as captured:
            report._registered_font()
        self.assertEqual(captured.exception.code, "PDF_FONT_UNAVAILABLE")
        self.assertIs(captured.exception.__cause__, cause)

    def test_unexpected_font_failure_propagates(self):
        error = RuntimeError("unexpected programmer error")
        with patch.object(report.Path, "is_file", return_value=True), \
                patch("reportlab.pdfbase.pdfmetrics.getRegisteredFontNames", return_value=[]), \
                patch("reportlab.pdfbase.ttfonts.TTFont", side_effect=error), \
                self.assertRaises(RuntimeError) as captured:
            report._registered_font()
        self.assertIs(captured.exception, error)


if __name__ == "__main__":
    unittest.main()
