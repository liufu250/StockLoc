"""手机访问：局域网 HTTPS 服务、配对鉴权与读写桥。

- 明文 HTTP 是主路径，TLS 可选（见 docs/手机API契约.md §1.1）。
- 只读接口在 `api_read.py`（阶段 2），写接口在 `api_write.py` + `intents.py`
  （阶段 3：格位字段级写入、待入库、入库结果、变动记录撤销）。
"""

APP_NAME = "库位管家 StockLoc"
API_VERSION = 1
