import os
import sys

# Đảm bảo đường dẫn worker-ai nằm trong sys.path khi chạy test
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

