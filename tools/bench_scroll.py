# SPDX-License-Identifier: GPL-3.0-or-later
"""Touch 滚动基准：假数据、全屏，程序化滚动，输出每步耗时与每步绘制的卡片数。

用法: bench_scroll.exe [结果文件路径]（默认写到 exe 同目录 bench.txt）
"""

import os
import statistics
import sys
import time

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.touch.fake import FakeService
from app.touch.window import TouchWindow


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.abspath(sys.argv[0])), "bench.txt")
    app = QApplication(sys.argv)
    w = TouchWindow(FakeService(count=60), state_refresh_ms=0, list_refresh_ms=0, use_cache=False)
    w.set_fullscreen(True)
    w.start()

    def run():
        pix = QPixmap(200, 200)
        pix.fill(QColor("#88aacc"))
        w.cp.set_icon("fake.light.v1", pix)
        w.dev_grid.invalidate()
        for _ in range(20):
            app.processEvents()
            time.sleep(0.05)
        grid = w.dev_grid
        calls = [0]
        orig = grid._pixmap

        def counted(*a):
            calls[0] += 1
            return orig(*a)
        grid._pixmap = counted

        times, counts = [], []
        pos = 0
        for _ in range(120):
            pos = (pos + 24) % max(1, int(grid._max_off()))
            calls[0] = 0
            t = time.perf_counter()
            grid._set_offset(pos)
            app.processEvents()
            times.append((time.perf_counter() - t) * 1000)
            counts.append(calls[0])
        times.sort()
        text = (f"viewport={grid.width()}x{grid.height()} dpr={grid.devicePixelRatioF()} "
                f"max={grid._max_off():.0f}\n"
                f"frame ms: median={statistics.median(times):.1f} "
                f"p90={times[int(len(times) * .9)]:.1f} max={times[-1]:.1f}\n"
                f"cards painted per step: median={statistics.median(counts)} max={max(counts)}\n")
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        app.quit()

    QTimer.singleShot(1500, run)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
