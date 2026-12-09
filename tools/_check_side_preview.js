// 在 node 里跑 side_preview_js 生成的脚本，验证 T-/B- 前缀、两种颜色、清空、告警。
// 用法：node tools/_check_side_preview.js <fixture 目录>
//   目录里要有（由 tests/test_weld_side_highlight.py 生成）：
//     preview.js   side_preview_js 的函数体（带 payload 形参）
//     files.json   导出 HTML 里的 window.files
//     refs.json    {"top": [...], "bottom": [...]}
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const dir = path.resolve(process.argv[2] || ".tmp_test/side_preview");
const previewFn = fs.readFileSync(path.join(dir, "preview.js"), "utf8");
const filesRaw = fs.readFileSync(path.join(dir, "files.json"), "utf8");
const refs = JSON.parse(fs.readFileSync(path.join(dir, "refs.json"), "utf8"));

function makeWindow(extra) {
  return Object.assign(
    {
      files: JSON.parse(filesRaw),
      __stocklocSideIds: [],
      __stocklocSideColors: {},
      _MSG_BUS_: { rpcCall: () => {} },
    },
    extra || {}
  );
}

function run(payload, win, warnings) {
  const calls = [];
  win._MSG_BUS_.rpcCall = (topic, args) => calls.push([topic, args]);
  const sandbox = {
    window: win,
    document: { querySelectorAll: () => [] },
    console: {
      warn: (...a) => (warnings || []).push(a.join(" ")),
      error: () => {},
      log: () => {},
    },
    JSON,
  };
  vm.createContext(sandbox);
  const result = vm.runInContext(previewFn, sandbox)(payload);
  return { result, calls, win };
}

let failed = 0;
function check(name, cond, detail) {
  if (cond) {
    console.log("ok   " + name);
  } else {
    failed++;
    console.log("FAIL " + name + (detail ? " :: " + detail : ""));
  }
}

// 1) 分层 payload：顶层蓝、底层橙。
//    ID 有两套拼法（实机 WebView2 认 top-/bottom-，历史版本认 T-/B-），
//    每个位号都会发两条，引擎哪种拼法对得上就亮哪个。
const warnings = [];
const layered = run({ top: refs.top, bottom: refs.bottom }, makeWindow(), warnings);
const adds = layered.calls.filter((c) => c[1][1] === true);
const topAdds = adds.filter((c) => c[1][0].startsWith("top-"));
const botAdds = adds.filter((c) => c[1][0].startsWith("bottom-"));
const topLegacy = adds.filter((c) => c[1][0].startsWith("T-"));
const botLegacy = adds.filter((c) => c[1][0].startsWith("B-"));
check("分层：每个顶层元件都点亮", topAdds.length === refs.top.length, String(topAdds.length));
check("分层：每个底层元件都点亮", botAdds.length === refs.bottom.length, String(botAdds.length));
check("分层：顶层 top-default-1", adds.some((c) => c[1][0] === "top-default-1"));
check("分层：底层 bottom-default-1", adds.some((c) => c[1][0] === "bottom-default-1"));
check(
  "分层：旧拼法也一起发（T-/B- 那套）",
  topLegacy.length === refs.top.length && botLegacy.length === refs.bottom.length,
  topLegacy.length + "/" + botLegacy.length
);
const topColors = new Set(topAdds.map((c) => JSON.stringify(c[1][2])));
const botColors = new Set(botAdds.map((c) => JSON.stringify(c[1][2])));
check("分层：顶层一个颜色", topColors.size === 1, [...topColors].join(" "));
check("分层：底层一个颜色", botColors.size === 1, [...botColors].join(" "));
check(
  "分层：两层颜色不同",
  JSON.stringify([...topColors][0]) !== JSON.stringify([...botColors][0]),
  [...topColors][0] + " vs " + [...botColors][0]
);
check(
  "分层：结果统计",
  layered.result.applied === 2 * (refs.top.length + refs.bottom.length) &&
    layered.result.top === 2 * refs.top.length &&
    layered.result.bottom === 2 * refs.bottom.length,
  JSON.stringify(layered.result)
);
check("分层：没有告警", warnings.length === 0, warnings.join(" | "));

// 2) 只给顶面：底层一个都不点亮
const topOnly = run({ top: refs.top, bottom: [] }, makeWindow());
check(
  "只顶面：底层不亮",
  !topOnly.calls.some((c) => /^(B-|bottom-)/.test(c[1][0]))
);
check(
  "只顶面：顶层全亮",
  topOnly.calls.filter((c) => /^(T-|top-)/.test(c[1][0]) && c[1][1] === true).length ===
    2 * refs.top.length
);

// 3) 清空：把所有旧 ID 都关掉
const lit = run({ top: refs.top, bottom: refs.bottom }, makeWindow());
const clearWin = makeWindow({
  __stocklocSideIds: lit.win.__stocklocSideIds,
  __stocklocSideColors: lit.win.__stocklocSideColors,
});
const cleared = run({ top: [], bottom: [] }, clearWin);
check(
  "清空：所有旧 ID 都关掉",
  cleared.calls.filter((c) => c[1][1] === false).length === lit.calls.filter((c) => c[1][1] === true).length,
  String(cleared.calls.length)
);
check("清空：没有新增", cleared.result.applied === 0, JSON.stringify(cleared.result));

// 4) 老写法（一串位号）仍能点亮，两层都查
const legacy = run(refs.top.concat(refs.bottom), makeWindow());
check("老写法：顶层能点", legacy.calls.some((c) => c[1][0] === "top-default-1"));
check("老写法：底层能点", legacy.calls.some((c) => c[1][0] === "bottom-default-1"));
check("老写法：旧拼法也在", legacy.calls.some((c) => c[1][0] === "T-default-1"));

// 5) 完全匹配不上时给告警，而不是静默
const missWarn = [];
const none = run({ top: ["NOPE1"], bottom: ["NOPE2"] }, makeWindow(), missWarn);
check("对不上：有 console.warn", missWarn.length > 0, missWarn.join(" | "));
check("对不上：没有 RPC", none.calls.length === 0, String(none.calls.length));

// 6) 重复调用也必须重新上色：立创页面自己也会用青色 setModelChecked，会把我们的颜色顶掉
const first = run({ top: ["U8"], bottom: [] }, makeWindow());
const second = run(
  { top: ["U8"], bottom: [] },
  makeWindow({
    __stocklocSideIds: first.win.__stocklocSideIds,
    __stocklocSideColors: first.win.__stocklocSideColors,
  })
);
check(
  "重复调用：重新上色（顶回页面自己的青色）",
  second.calls.some((c) => c[1][0] === "top-default-1" && c[1][1] === true),
  JSON.stringify(second.calls)
);

console.log(failed ? "FAILED " + failed : "ALL OK");
process.exit(failed ? 1 : 0);
