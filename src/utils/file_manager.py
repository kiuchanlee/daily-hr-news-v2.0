import os
from datetime import datetime
from utils.pipeline_config import now_kst

def get_today_folder():
    today = now_kst().strftime("%Y-%m-%d")
    return os.path.join("data", today)

def get_today_filename(name):
    return name
