# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Touch 入口（低配触屏平板）。

用法: .venv\\Scripts\\python.exe touch.py [--fake] [--windowed]
  --fake      使用离线假服务（不联网）
  --windowed  普通窗口（默认全屏，适合挂墙中控）
"""

import os
import sys

# 无控制台（打包的 --windowed）时 stdout/stderr 为 None，mijiaAPI 的日志器会对其调用 isatty()
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w"))


def main() -> int:
    from PySide6.QtWidgets import QApplication

    # 全程软件渲染最稳：Atom 核显的 ANGLE/D3D 路径在老驱动上常有问题，
    # 而 QWidget 本就走 raster，不需要 GPU
    app = QApplication(sys.argv)
    app.setApplicationName("MiHome-Touch")

    from app.touch.window import TouchWindow

    if "--fake" in sys.argv:
        from app.touch.fake import FakeService
        service = FakeService(delay=0.3)
    else:
        from app.core.service import MijiaService
        service = MijiaService()

    window = TouchWindow(service)
    if "--windowed" in sys.argv:
        window.resize(900, 600)
        window.show()
    else:
        window.set_fullscreen(True)
    window.start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
