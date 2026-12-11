"""SagePT 测试包。

有 `__init__.py` 是为了让 `unittest` 的发现机制能把本目录当包导入
（`python -m unittest discover -s tests/unit -t .`）。
没有它，`discover` 会直接报「Start directory is not importable」。
"""
