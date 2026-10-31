"""手机访问：局域网 HTTPS 服务、配对鉴权与读写桥。

阶段 1 只包含骨架：自签证书、配对 token、只读连接与写队列占位。
阶段 2 接上只读接口（见 docs/手机API契约.md）；HTTP 是主路径，TLS 可选。
"""

APP_NAME = "库位管家 StockLoc"
API_VERSION = 1
