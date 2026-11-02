"""ops 通过 WebDAV / 云盘中转的传输层（PC 端）。

对外只有三件事：

* ``DavClient``：最小 WebDAV 客户端（标准库，无第三方依赖）；
* ``DavTransport`` / ``build_transport``：发布、拉取、游标、压实；
* ``SyncState``：``data/sync_state.json`` 里的本地游标与已发布段号。

合并规则不在这里：所有 op 都交给 ``stockloc.replay.apply_ops``，与局域网/relay
两条传输共用同一份实现（``docs/远程同步方案.md`` §4.1）。
"""

from .client import DavAuthError, DavClient, DavConflict, DavError, DavNotFound
from .config import (
    DAV_BASE,
    DavSettings,
    clear_credentials,
    effective_base_url,
    load_settings,
    save_local_mode,
    save_settings,
)
from .state import SyncState, state_path
from .transport import (
    DavTransport,
    LibraryInfo,
    SyncResult,
    build_transport,
    ensure_library,
)

__all__ = [
    "DAV_BASE",
    "DavAuthError",
    "DavClient",
    "DavConflict",
    "DavError",
    "DavNotFound",
    "DavSettings",
    "DavTransport",
    "LibraryInfo",
    "SyncResult",
    "SyncState",
    "build_transport",
    "clear_credentials",
    "effective_base_url",
    "ensure_library",
    "load_settings",
    "save_local_mode",
    "save_settings",
    "state_path",
]
