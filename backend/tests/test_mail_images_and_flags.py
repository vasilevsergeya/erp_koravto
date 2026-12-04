import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from app.integrations.mail_delivery import reply_message
from app.services import mail_images
from app.services.mail_jobs import change_imap_flag


class MailImageAndFlagTests(unittest.TestCase):
    def test_preview_and_idempotent_inline_index(self):
        image = BytesIO()
        Image.new("RGB", (1920, 960), "blue").save(image, format="PNG")
        data = image.getvalue()
        with tempfile.TemporaryDirectory() as tmp, patch.object(mail_images, "ROOT", Path(tmp)):
            entries = mail_images.save_images("box", "abc", [
                ("1", 0, "part", "image/png", data), ("2", None, "", "image/png", data)])
            meta = mail_images.image_metadata({"attachments": ["part"]}, entries)
            self.assertEqual(mail_images.image_metadata(meta, entries), meta)
            self.assertEqual(meta["image_mime_types"], {"0": "image/png", "1": "image/png"})
            self.assertEqual(meta["archived_inline_sections"], {"1": "2"})
            objects = list((Path(tmp) / "objects").glob("*/*"))
            self.assertEqual(len(objects), 1)
            for size in (160, 320, 640):
                preview = mail_images.thumbnail(objects[0], size)
                self.assertEqual(preview.media_type, "image/webp")
                with Image.open(BytesIO(preview.body)) as result:
                    self.assertEqual(result.size, (size, size // 2))

    def test_only_named_message_changes_its_seen_flag(self):
        client = MagicMock()
        client.search.return_value = [17]
        change_imap_flag(client, {}, "", "2a", False)
        client.search.assert_called_once_with(["X-GM-MSGID", "42"])
        client.add_flags.assert_called_once_with([17], [b"\\Seen"], silent=True)
        change_imap_flag(client, {}, "", "2a", True)
        client.remove_flags.assert_called_once_with([17], [b"\\Seen"], silent=True)

    def test_compose_subject_and_employee_signature(self):
        mail = reply_message("a@example.test", "b@example.test", "<one@example.test>",
                             {"new_message": True, "subject": "Order", "signature": "Alice\nSales"}, "Hello")
        self.assertEqual(mail["Subject"], "Order")
        self.assertIsNone(mail["In-Reply-To"])
        self.assertEqual(mail.get_body().get_content().strip(), "Hello\n\nAlice\nSales")
