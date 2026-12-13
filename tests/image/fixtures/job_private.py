"""Check the actual environment inherited through resource_usage and the helper import."""
import os
import subprocess
import sys
import helper_mod

assert helper_mod.MARKER == "HELPER-OK"
assert __file__.endswith("job_private.pyc")
assert os.stat(__file__).st_mode & 0o777 == 0o700
assert not {"SCRIPT_URL", "HELPER_URLS", "CHROME_PROFILE_URL"}.intersection(os.environ)
subprocess.run([sys.executable, "-c", "import os; assert 'SCRIPT_URL' not in os.environ"], check=True)
print("PRIVATE-JOB-OK")
