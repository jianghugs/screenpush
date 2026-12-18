# vendor — 内置第三方纯 Python 库

## segno 1.6.6

- 用途：服务端本地生成 SVG 二维码（`app.py` 的 `qr_svg()`），不访问任何外部服务。
- 来源：PyPI `segno-1.6.6-py3-none-any.whl`（https://pypi.org/project/segno/ ，上游 https://github.com/heuer/segno）。
- 许可：BSD-3-Clause，Copyright (c) 2016 - 2025, Lars Heuer；许可证原文见 `segno/LICENSE`。
- 仅保留运行所需模块：`segno/__init__.py`、`consts.py`、`encoder.py`、`utils.py`、`writers.py`
  （未改动代码；`cli.py`、`helpers.py` 与类型存根未收录）。
- 纯 Python、无第三方依赖，兼容 `python:3.12-slim`。

更新方式：下载对应 wheel，解压上述文件覆盖 `segno/`，并同步 `segno/LICENSE` 与本说明。
`Dockerfile` 通过 `COPY vendor ./vendor` 打进镜像。
