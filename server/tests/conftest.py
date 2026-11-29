import os

# The engine runs inline in tests, and a request waits for the job it asked for, so a test that
# asks for a report gets it built rather than a progress answer.
os.environ.setdefault("SORTIELOG_ENGINE", "inline")
os.environ.setdefault("SORTIELOG_JOB_WAIT", "60")
