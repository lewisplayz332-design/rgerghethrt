import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8080')}"
# One worker: running processes and their logs live in this process.
workers = 1
threads = 16
timeout = 120
