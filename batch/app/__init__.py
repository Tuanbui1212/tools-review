"""Process batch dọn dẹp (D074, D077): project riêng, KHÔNG nằm trong API Main.

    python -m app            # chạy liên tục, mỗi BATCH_TICK_SECONDS (mặc định 60 s) 1 lượt
    python -m app --once     # chạy 1 lượt rồi thoát (cron / kiểm tra tay)

Xem app/runner.py. Logic dọn dùng chung với Main nằm ở ../shared (crt_shared.task_sweeper,
crt_shared.storage_cleanup).
"""

__version__ = "0.1.0"
