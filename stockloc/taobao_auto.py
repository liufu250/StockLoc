"""淘宝自动询价的纯逻辑：登录态判定、读价脚本、候选匹配、整包识别。

只做「读用户自己看得见的页面」这一件事，不碰淘宝的私有接口，也不绕验证码：

* **登录态**：页面导航里有没有昵称 / 是不是停在 ``login.taobao.com`` /
  有没有「亲，请登录」。读不到就当没登录——先让用户扫码或账号密码登录，
  绝不拿匿名页面的价格当成交价。
* **读价**：页面上「商品链接 + 附近文字 + ¥数字」成对收下来，交给
  :func:`stockloc.buylist.taobao_offers` 过滤；版面改了就返回空，不猜。
* **匹配**：淘宝标题很乱（``10K`` / ``10kΩ`` / ``1002`` / ``0.1uF``），
  只写「值和封装都对得上」的那一条；对不上就留空让用户手填。宁可少写一条，
  也不把 0402 的价写到 0603 上。
* **整包**：只认明确的 ``100只/包``、``1包=100只``、``×100`` 写法，
  光写「100只」的不猜（猜错小计差一百倍）。

界面在 ``ui/taobao_panel.py``（内嵌浏览器）和 ``ui/taobao_runner.py``
（逐行跑的定时器状态机），这里不依赖 Qt，方便无头测试。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

from .bom import display_pn
from .buylist import BuyItem, TaobaoOffer, fmt_money, is_stale, taobao_query, taobao_url

TAOBAO_HOME = "https://www.taobao.com/"
LOGIN_URL = "https://login.taobao.com/member/login.jhtml"

# ---------------------------------------------------------------- 页面脚本

# 登录态：只读导航栏上的「你是谁」和「请登录」，外加淘宝自己写的 cookie
# （tracknick 是登录后才有、且 JS 可读的昵称）。读不到就当没登录。
_JS_STATE = r"""
  const norm = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const compact = (s) => String(s == null ? '' : s).replace(/\s+/g, '');
  const href = String(location.href || '');
  const body = document.body ? String(document.body.innerText || '') : '';
  const loginHost = /login\.(?:taobao|tmall)\.com|passport\.(?:taobao|tmall)\.com/.test(href);
  const verify = /滑动验证|拖动滑块|安全验证|请输入验证码|验证码|访问过于频繁|流量异常|请完成验证|punish/i
    .test(href + ' ' + body);
  let nick = '';
  const nickSelectors = [
    '.site-nav-login-info-nick', '.site-nav-user-nick', '#J_UserName',
    '.user-nick', '[class*="login-info-nick"]', '[class*="userNick"]'
  ];
  for (const sel of nickSelectors) {
    const el = document.querySelector(sel);
    const text = norm(el && el.textContent);
    if (text && text.length <= 24 && text.indexOf('登录') < 0) { nick = text; break; }
  }
  const cookie = String(document.cookie || '');
  if (!nick) {
    const m = cookie.match(/(?:^|;\s*)tracknick=([^;]+)/);
    if (m) {
      try { nick = decodeURIComponent(m[1].replace(/\+/g, ' ')); } catch (e) { nick = m[1]; }
    }
  }
  const cookieLogin = /(?:^|;\s*)(?:tracknick|lgc|_nk_)=/.test(cookie);
  const wall = !nick && /亲[，,]\s*请登录|请先登录|登录后查看|扫码登录|账号登录/.test(body);
  const loggedIn = !loginHost && !verify && (
    !!nick || (cookieLogin && !wall) || (!wall && /退出登录/.test(body))
  );
"""

LOGIN_JS = (
    "(() => {\n"
    + _JS_STATE
    + """
  return JSON.stringify({
    href: href, nick: nick, loggedIn: loggedIn, wall: wall, verify: verify,
    loginHost: loginHost, cookieLogin: cookieLogin
  });
})()"""
)

# 读价：从每个带「商品链接」的卡片往上找一层带 ¥ 的容器，取标题 + 价格 +
# 销量；同一商品只收一次。只认完整链接，读不到就返回空数组。
_JS_ROWS = r"""
  const out = [];
  const seen = new Set();
  const itemHref = (el) => {
    const raw = String((el && el.getAttribute && el.getAttribute('href')) || '');
    return /item\.taobao\.com|detail\.tmall\.com|item\.tmall\.com|click\.taobao\.com/.test(raw) ? raw : '';
  };
  const priceOf = (text) => {
    const t = compact(text);
    const m = t.match(/[¥￥]\s*(\d+(?:\.\d+)?)(?:\s*[-~至]\s*[¥￥]?\s*(\d+(?:\.\d+)?))?/);
    if (!m) return null;
    const low = parseFloat(m[1]);
    const high = m[2] ? parseFloat(m[2]) : null;
    if (!isFinite(low) || low <= 0) return null;
    return { low: low, high: high && high > low ? high : null };
  };
  const priceEl = (el) => {
    const text = norm(el && el.textContent);
    if (!text || text.length > 40) return null;
    // 销量、优惠券、运费这些文字里也有数字，不能当商品价
    if (/人付款|人购买|月销|已售|运费|满减|优惠|券|分期/.test(text)) return null;
    return priceOf(text);
  };
  const priceInCard = (card) => {
    // 先找真正的价格元素；找不到就不猜，别拿卡片里随便一个 ¥ 数字凑数
    const sels = [
      '[class*="priceInt"]', '[class*="priceFloat"]', '[class*="Price"]',
      '[class*="price"]', '.price', 'strong'
    ];
    for (const sel of sels) {
      for (const el of card.querySelectorAll(sel)) {
        const price = priceEl(el);
        if (price) return price;
      }
    }
    return null;
  };
  const titleIn = (card, anchor) => {
    const own = norm((anchor.getAttribute('title') || anchor.textContent || ''));
    if (own.length >= 6 && !/[¥￥]\s*\d/.test(own)) return own;
    for (const sel of ['[class*="title"]', '[class*="Title"]', 'h3', 'h2', 'h1']) {
      const el = card.querySelector(sel);
      const text = norm(el && el.textContent);
      if (text.length >= 6) return text;
    }
    const lines = String(card.innerText || '').split('\n').map(norm)
      .filter((line) => line.length >= 6 && !/[¥￥]\s*\d/.test(line));
    return lines[0] || '';
  };
  const shopIn = (card) => {
    for (const sel of [
      '[class*="shopName"]', '[class*="shop-name"]', '[class*="shopNick"]',
      '[class*="seller"]', '[class*="Shop"]', 'a[href*="shop"]'
    ]) {
      const el = card.querySelector(sel);
      const text = norm(el && el.textContent);
      if (text && text.length >= 2 && text.length <= 40
          && !/进店|店铺|客服|收藏/.test(text)) return text;
    }
    const m = norm(card.innerText || '')
      .match(/([\u4e00-\u9fa5A-Za-z0-9·]{2,20}(?:旗舰店|专营店|专卖店|企业店|工厂店))/);
    return m ? m[1] : '';
  };
  const cardIds = (el) => {
    const ids = new Set();
    for (const a of el.querySelectorAll('a[href]')) {
      const href = a.getAttribute('href') || '';
      if (!/item\.taobao\.com|detail\.tmall\.com|item\.tmall\.com/.test(href)) continue;
      const m = href.match(/[?&]id=(\d+)/);
      if (m) ids.add(m[1]);
    }
    return ids;
  };
  for (const a of document.querySelectorAll('a[href]')) {
    const raw = itemHref(a);
    if (!raw) continue;
    const key = (raw.match(/[?&]id=(\d+)/) || [])[1] || raw.split('&')[0];
    if (!key || seen.has(key)) continue;
    let card = a;
    let price = null;
    for (let i = 0; i < 6 && card; i += 1) {
      const ids = cardIds(card);
      // 往上爬到包含别的商品就说明这层太大了，再往上会读到别家的价
      if (ids.size > 1) break;
      price = priceInCard(card);
      if (price) break;
      card = card.parentElement;
    }
    if (!card || !price) continue;
    const text = String(card.innerText || '');
    seen.add(key);
    const sales = (compact(text).match(/(\d+(?:\.\d+)?万?)\+?人(?:付款|购买|已买)/) || [])[1] || '';
    out.push({
      href: raw.indexOf('//') === 0 ? 'https:' + raw : raw,
      title: titleIn(card, a).slice(0, 160),
      price: price.low,
      priceHigh: price.high,
      sales: sales,
      shop: shopIn(card).slice(0, 40)
    });
    if (out.length >= 24) break;
  }
"""

PAGE_JS = (
    "(() => {\n"
    + _JS_STATE
    + _JS_ROWS
    + """
  return JSON.stringify({
    href: href, nick: nick, loggedIn: loggedIn, wall: wall, verify: verify,
    loginHost: loginHost, cookieLogin: cookieLogin, ready: String(document.readyState || ''),
    rows: out, text: body.slice(0, 1500)
  });
})()"""
)

# 把淘宝登录页切到「账号密码登录」：先点已知的选择器，再按文字找叶子节点点。
# 账号密码只输入到淘宝页面里，程序不读、不存（登录态靠浏览器的 cookie）。
SWITCH_PASSWORD_JS = r"""
(() => {
  const norm = (s) => String(s == null ? '' : s).replace(/\s+/g, '').trim();
  const visible = (el) => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
  const sels = [
    '#J_Quick2Static', '.password-login-tab-item', 'a.password-login',
    '.login-blocks .password-login', '[class*="password-login"]'
  ];
  for (const sel of sels) {
    const el = document.querySelector(sel);
    if (visible(el)) { el.click(); return JSON.stringify({ ok: true, how: sel }); }
  }
  const wanted = ['密码登录', '账号密码登录', '账户密码登录', '账号登录'];
  for (const el of document.querySelectorAll('a,button,span,div,li,label')) {
    if (!visible(el)) continue;
    const own = Array.from(el.childNodes)
      .filter((node) => node.nodeType === 3)
      .map((node) => node.textContent).join('').trim();
    if (!own || own.length > 8 || wanted.indexOf(own) < 0) continue;
    el.click();
    return JSON.stringify({ ok: true, how: 'text:' + own });
  }
  return JSON.stringify({ ok: false, how: 'not-found' });
})()
"""

# 兼容旧名字：面板里原来就叫 SCRAPE_JS
SCRAPE_JS = PAGE_JS


# ---------------------------------------------------------------- 登录态

@dataclass(frozen=True)
class LoginState:
    """一页淘宝的登录态。``checked=False`` 表示根本没读到页面。"""

    logged_in: bool = False
    nick: str = ""
    url: str = ""
    wall: bool = False
    verify: bool = False
    cookie_login: bool = False
    checked: bool = False
    reason: str = ""

    @property
    def label(self) -> str:
        if self.verify:
            return "淘宝要求完成安全验证（滑块/验证码）"
        if self.logged_in:
            return f"已登录淘宝：{self.nick}" if self.nick else "已登录淘宝"
        if not self.checked:
            return "还没读到淘宝页面"
        return "还没登录淘宝"

    def to_dict(self) -> dict:
        return {
            "logged_in": self.logged_in,
            "nick": self.nick,
            "url": self.url,
            "wall": self.wall,
            "verify": self.verify,
            "cookie_login": self.cookie_login,
            "checked": self.checked,
            "reason": self.reason,
        }


def _json_object(value) -> dict | None:
    """把 WebView2 / WebEngine 的返回值统一成 dict；读不出的返回 None。"""
    if value is None:
        return None
    if isinstance(value, Mapping):
        if value.get("success") is False:
            return None
        result = value.get("result")
        if result is not None and isinstance(result, (str, Mapping)):
            return _json_object(result)
        return dict(value)
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 —— 坏字节就当没读到
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text.startswith("{"):
            return None
        try:
            data = json.loads(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    return None


def parse_login_state(value) -> LoginState:
    """页面脚本返回值 → :class:`LoginState`；读不出就当选「没登录」。"""
    data = _json_object(value)
    if data is None:
        return LoginState(checked=False, reason="没有读到淘宝页面（浏览器还没打开）")
    return LoginState(
        logged_in=bool(data.get("loggedIn")),
        nick=str(data.get("nick") or "").strip(),
        url=str(data.get("href") or ""),
        wall=bool(data.get("wall")),
        verify=bool(data.get("verify")),
        cookie_login=bool(data.get("cookieLogin")),
        checked=True,
    )


@dataclass(frozen=True)
class ProbeResult:
    """一次搜索页读价的结果：商品行 + 这一页的登录/验证状态。"""

    rows: list[dict] = field(default_factory=list)
    state: LoginState = field(default_factory=LoginState)
    text: str = ""
    ready: str = ""

    @property
    def empty_result(self) -> bool:
        """页面已经加载完，并且明确说「没搜到」。"""
        if self.rows or self.text == "":
            return False
        return bool(re.search(r"没有找到|未找到|暂无相关|找不到|没有相关", self.text))

    @property
    def loaded(self) -> bool:
        return self.ready == "complete"


def parse_probe(value) -> ProbeResult:
    """读价脚本返回值 → :class:`ProbeResult`；兼容旧的「只返回数组」。"""
    if isinstance(value, (list, tuple)):
        rows = [row for row in value if isinstance(row, Mapping)]
        return ProbeResult(rows=[dict(row) for row in rows])
    if isinstance(value, Mapping) and value.get("result") is not None:
        return parse_probe(value.get("result"))
    data = _json_object(value)
    if data is None:
        return ProbeResult()
    rows = data.get("rows")
    clean = [dict(row) for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []
    return ProbeResult(
        rows=clean,
        state=parse_login_state(data),
        text=str(data.get("text") or ""),
        ready=str(data.get("ready") or ""),
    )


# ---------------------------------------------------------------- 匹配

_NON_KEY = re.compile(r"[^0-9a-z.]+")
_CAP_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([pnum])f$", re.I)
_CAP_SHORT_RE = re.compile(r"^(\d)([pnum])(\d+)$", re.I)
_RES_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([rkm]?)$", re.I)
_CAP_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}
_SIZE_PKGS = (
    "01005", "0201", "0402", "0603", "0805", "1206", "1210", "1218",
    "1812", "2010", "2512", "3225", "3216", "4532", "2016", "1608",
)
_FAMILY_RE = re.compile(
    r"(sot|sod|sop|soic|ssop|tssop|msop|qfn|dfn|lqfp|tqfp|bga|dip|to|do|sip|mlf)[-]?(\d{1,4})"
)
_DISCRETE_PKGS = ("sma", "smb", "smc")
_EIA_HINT_RE = re.compile(r"电阻|Ω|欧|ohm", re.I)
_BARE_COUNT_RE = re.compile(r"(?<!\d)(\d{2,5})\s*(?:个|只|片|颗|支)(?![0-9])")
_COUNT_PHRASE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:个|只|片|颗|支|件|pcs|PCS)", re.I)


def strip_count_phrases(text: str) -> str:
    """去掉「100只」「50 个」这类数量词，免得把整包数当成电阻值。"""
    return _COUNT_PHRASE_RE.sub(" ", str(text or ""))


def normalize_key(text: str) -> str:
    """标题/料号归一化：小写、Ω 去掉、空格和符号统一成 ``-``。"""
    value = str(text or "").lower()
    for token in ("Ω", "ω", "欧姆", "欧"):
        value = value.replace(token, "")
    value = value.replace("µ", "u").replace("μ", "u")
    value = _NON_KEY.sub("-", value)
    return value.strip("-")


def _has_key(title_norm: str, key: str) -> bool:
    """标题里有没有这个值/型号，且前后不是别的数字字母（1K 不能命中 1K2）。"""
    if not key:
        return False
    pattern = r"(?<![0-9a-z.])" + re.escape(key) + r"(?![0-9a-z.])"
    return re.search(pattern, title_norm) is not None


def _fmt_num(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _cap_pf(base: str) -> float | None:
    """``100nF`` / ``0.1uF`` / ``4u7`` → 皮法值；不是电容值返回 None。"""
    text = str(base or "").strip()
    match = _CAP_RE.match(text)
    if match:
        try:
            return float(match.group(1)) * _CAP_MULT[match.group(2).lower()] / 1e-12
        except (KeyError, ValueError):
            return None
    match = _CAP_SHORT_RE.match(text)
    if match:
        number = float(f"{match.group(1)}.{match.group(3)}")
        return number * _CAP_MULT[match.group(2).lower()] / 1e-12
    return None


def cap_aliases(base: str) -> list[str]:
    """同一容量的其它写法：100nF ↔ 0.1uF ↔ 100000pF。"""
    pf = _cap_pf(base)
    if not pf or pf <= 0:
        return []
    aliases = []
    for unit, scale in (("pf", 1.0), ("nf", 1e3), ("uf", 1e6)):
        value = pf / scale
        if value < 1e-6:
            continue
        aliases.append(f"{_fmt_num(value)}{unit}")
    return aliases


def eia_codes(base: str) -> list[str]:
    """电阻的 EIA 三位/四位码：10K → 103 / 1002；4.7K → 472 / 4701。"""
    match = _RES_RE.match(str(base or "").strip())
    if not match:
        return []
    try:
        number = float(match.group(1))
    except ValueError:
        return []
    multiplier = {"": 1.0, "r": 1.0, "k": 1e3, "m": 1e6}[match.group(2).lower()]
    value = number * multiplier
    if value < 10:
        return []
    codes: list[str] = []
    for exp in range(0, 7):
        mantissa = value / (10**exp)
        if abs(mantissa - round(mantissa)) > 1e-6:
            continue
        digits = int(round(mantissa))
        if 10 <= digits <= 99:
            codes.append(f"{digits}{exp}")
        elif 100 <= digits <= 999:
            codes.append(f"{digits}{exp}")
    # 只留最规范的两位/三位有效数字写法（"1002" 与 "103" 都常见）
    return codes[:2]


def package_tokens(text: str) -> set[str]:
    """从封装/标题里认出标准封装名：``0603``、``LQFP-48`` → ``lqfp48``。"""
    norm = normalize_key(text)
    found: set[str] = set()
    for size in _SIZE_PKGS:
        if re.search(rf"(?<!\d){size}(?!\d)", norm):
            found.add(size)
    for match in _FAMILY_RE.finditer(norm):
        found.add(match.group(1) + str(int(match.group(2))))
    for name in _DISCRETE_PKGS:
        if re.search(rf"(?<![0-9a-z]){name}(?![0-9a-z])", norm):
            found.add(name)
    return found


def packages_compatible(item_package: str, title: str) -> bool | None:
    """封装比较：True 对得上 / False 明显冲突 / None 判断不了（封装备注不清）。"""
    item_pkgs = package_tokens(item_package)
    if not item_pkgs:
        return None
    title_pkgs = package_tokens(title)
    if not title_pkgs:
        return None
    if item_pkgs & title_pkgs:
        return True
    # SMA/SMB/SMC 和 DO-214 系列是同一类焊盘
    if "do214" in title_pkgs and item_pkgs & set(_DISCRETE_PKGS):
        return True
    return False


def value_keys(item: BuyItem) -> list[tuple[str, int]]:
    """这一行可以拿来对标题的键：全值（3 分）、型号前缀（2/1 分）、单位别名（2 分）。"""
    base = display_pn(item.base or item.pn or "")
    keys: list[tuple[str, int]] = []
    primary = normalize_key(base)
    if primary:
        keys.append((primary, 3))
    segments = [part for part in re.split(r"[-_/\s]+", base) if part]
    if len(segments) >= 3:
        for take in range(len(segments) - 1, 1, -1):
            key = normalize_key("-".join(segments[:take]))
            if key and all(key != existing for existing, _ in keys):
                keys.append((key, 2 if take >= 3 else 1))
    for alias in cap_aliases(base):
        key = normalize_key(alias)
        if key and all(key != existing for existing, _ in keys):
            keys.append((key, 2))
    return keys


def _matches_value(item: BuyItem, title: str, title_norm: str) -> int:
    best = 0
    for key, weight in value_keys(item):
        if _has_key(title_norm, key):
            best = max(best, weight)
    if best:
        return best
    # EIA 码只在标题明确是电阻时才认：103 也可能是 10nF 电容的写法
    if _EIA_HINT_RE.search(title):
        for code in eia_codes(item.base or item.pn):
            if _has_key(title_norm, code):
                return 2
    return 0


def _implausible_price(item: BuyItem, offer: TaobaoOffer) -> str:
    """价格明显不像「一个」的价：整包价被当成单价、或读到了别的数字。

    搜索卡片上的价格可能是整包价、也可能把优惠/销量读进来。宁可这一行留空，
    也不把差 100 倍的价写进清单——用户双击商品页手填一次就好。
    """
    unit = float(offer.price or 0) / max(1, int(offer.pack or 1))
    name = (item.name or "").strip()
    limit = 0.0
    if "电阻" in name:
        limit = 2.0
    elif "电容" in name:
        limit = 5.0
    elif "电感" in name or "磁珠" in name:
        limit = 5.0
    if limit and unit > limit:
        return (
            f"价格 ¥{fmt_money(offer.price)} 不像一个的价"
            f"（可能是整包/读错），去商品页核对后再填"
        )
    lcsc = item.lcsc_price
    if lcsc and lcsc > 0 and unit > float(lcsc) * 50:
        return (
            f"价格 ¥{fmt_money(offer.price)} 是立创参考价的"
            f" {unit / float(lcsc):.0f} 倍，可能读错，去商品页核对后再填"
        )
    return ""


def score_offer(item: BuyItem, offer: TaobaoOffer) -> tuple[int, str]:
    """给一条候选打分；0 分表示不采用，第二个值是原因。"""
    title = offer.title or ""
    if offer.price is None:
        return 0, "没有价格"
    bad = _implausible_price(item, offer)
    if bad:
        return 0, bad
    compat = packages_compatible(item.package, title)
    if compat is False:
        return 0, "封装对不上"
    # 「100只」是整包数，不是阻值；对值之前先去掉数量词
    title_norm = normalize_key(strip_count_phrases(title))
    weight = _matches_value(item, title, title_norm)
    if not weight:
        return 0, "标题里没有这个值/型号"
    score = weight * 10
    if compat:
        score += 2
    name = (item.name or "").strip()
    if name and name not in ("（未建档）", "其他") and name in title:
        score += 1
    return score, ""


def bare_count(text: str) -> int | None:
    """标题里「100只」这种没写「/包」的数量（只用来提示，不自动当整包）。"""
    match = _BARE_COUNT_RE.search(str(text or ""))
    if not match:
        return None
    try:
        value = int(match.group(1))
    except ValueError:
        return None
    return value if value >= 10 else None


def pack_hint(title: str) -> str:
    count = bare_count(title)
    if not count:
        return ""
    return (
        f"标题写着「{count} 只」但没写「/包」：小计先按 1 个算，"
        f"如果是一整包卖，把这一行的「淘宝整包数」改成 {count}"
    )


@dataclass(frozen=True)
class OfferPick:
    """匹配结果：``offer`` 为空时 ``reason`` 说明为什么没写。"""

    offer: TaobaoOffer | None = None
    score: int = 0
    reason: str = ""
    note: str = ""
    matched: int = 0

    @property
    def ok(self) -> bool:
        return self.offer is not None

    def label(self, item: BuyItem) -> str:
        if self.offer is None:
            return f"{item.display}：{self.reason}"
        text = f"{item.display} → ¥{fmt_money(self.offer.price)}"
        if self.offer.pack > 1:
            text += f"（{self.offer.pack} 个/份）"
        return text


def _no_match_reason(item: BuyItem, total: int, rejects: Mapping[str, int]) -> str:
    if total <= 0:
        return "这一页没有读到带价格的商品"
    if not rejects:
        return f"读到 {total} 条，但没有一条对得上"
    # 挑出现最多的那条原因说清楚，别只丢一个「没找到」
    reason, count = max(rejects.items(), key=lambda pair: pair[1])
    detail = f"读到 {total} 条，其中 {count} 条{reason}"
    package = (item.package or "").strip()
    if reason == "封装对不上" and package:
        detail += f"（本行是 {package}）"
    if reason == "标题里没有这个值/型号":
        value = display_pn(item.base or item.pn)
        if value:
            detail += f"（没看到 {value}）"
    return detail


def pick_offer(
    item: BuyItem,
    offers: Iterable[TaobaoOffer],
    *,
    strategy: str = "price",
    used_shops: Iterable[str] = (),
) -> OfferPick:
    """从候选里挑一条：先取匹配分最高的，同分里按策略选。

    ``strategy="price"``：同分里取最便宜的（价格优先）。
    ``strategy="shop"``：同分里优先取前面已经选过的店铺（少快递、尽量在一家买），
    没有同店候选时再按价格。
    """
    items = [offer for offer in offers if offer is not None]
    scored: list[tuple[int, TaobaoOffer]] = []
    rejects: dict[str, int] = {}
    for offer in items:
        score, reason = score_offer(item, offer)
        if score:
            scored.append((score, offer))
        elif reason:
            rejects[reason] = rejects.get(reason, 0) + 1
    if not scored:
        reason = _no_match_reason(item, len(items), rejects)
        return OfferPick(offer=None, reason=reason, matched=len(items))
    top = max(score for score, _ in scored)
    candidates = [offer for score, offer in scored if score == top]
    if strategy == "shop":
        used = {shop for shop in used_shops if shop}
        preferred = [offer for offer in candidates if offer.shop in used]
        if preferred:
            candidates = preferred
    chosen = min(
        candidates,
        key=lambda offer: offer.price if offer.price is not None else float("inf"),
    )
    note = pack_hint(chosen.title) if chosen.pack <= 1 else ""
    return OfferPick(offer=chosen, score=top, note=note, matched=len(scored))


# ---------------------------------------------------------------- 批次

def plan_items(
    items: Iterable[BuyItem],
    *,
    only_missing: bool = True,
    max_age_days: float = 7,
) -> list[BuyItem]:
    """哪些行值得再问一次价：默认跳过 7 天内已经有过淘宝价的行。"""
    planned: list[BuyItem] = []
    for item in items:
        if only_missing and item.taobao_price is not None:
            if not is_stale(item.taobao_at, max_age_days):
                continue
        planned.append(item)
    return planned


def missing_price_items(items: Iterable[BuyItem]) -> list[BuyItem]:
    return [item for item in items if item.taobao_price is None]


__all__ = [
    "LOGIN_JS",
    "LOGIN_URL",
    "LoginState",
    "OfferPick",
    "PAGE_JS",
    "ProbeResult",
    "SCRAPE_JS",
    "SWITCH_PASSWORD_JS",
    "TAOBAO_HOME",
    "bare_count",
    "cap_aliases",
    "eia_codes",
    "missing_price_items",
    "normalize_key",
    "package_tokens",
    "pack_hint",
    "packages_compatible",
    "parse_login_state",
    "parse_probe",
    "pick_offer",
    "plan_items",
    "score_offer",
    "strip_count_phrases",
    "taobao_query",
    "taobao_url",
    "value_keys",
]
