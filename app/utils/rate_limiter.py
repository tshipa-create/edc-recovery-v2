from functools import wraps
import time
from threading import Lock, Semaphore

class RateLimiter:
    def __init__(self, max_requests, time_window=1):
        self.semaphore = Semaphore(max_requests)
        self.time_window = time_window
        self.lock = Lock()

    def __call__(self, func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            with self.semaphore:
                try:
                    return func(*args, **kwargs)
                finally:
                    time.sleep(self.time_window / 20)  # Ensure 20 requests per second
        return wrapper 