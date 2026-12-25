import os
import tempfile

# The test client calls itself "testserver", which a real deployment rejects.
os.environ.setdefault("PANDOCR_ALLOWED_HOSTS", "testserver")

# Tests save, change and delete tasks and settings. Never those of whoever runs them.
_data = tempfile.TemporaryDirectory(prefix="pandocr-tests-", ignore_cleanup_errors=True)
os.environ["PANDOCR_TASK_DATA_DIR"] = os.path.join(_data.name, "tasks")
os.environ.pop("PANDOCR_RUNTIME_SETTINGS_FILE", None)
os.environ.pop("PANDOCR_CONTROLLER_OCR_LEASE_STORE_FILE", None)
