# Gerber 离线三维资源

运行只需两份普通脚本，按 `three.min.js`、`viewer.js` 顺序内联。前者包含 Three.js **0.187.0 (r187)** 的 `window.THREE`、同版本 `THREE.OrbitControls` 和 `polygon-clipping`。不需要模块加载器、网络或 Node。`LICENSE.txt` 的全文也在包头，单文件 HTML 可以独立分发。

## 包装约定

- 在脚本前提供有实际宽高的 `#viewport`、`#ref-label`、`window.fabData` 和回调。按钮、标题和原生回退由包装层管理。需要 WebGL 2。
- `width`、`height`、`thickness` 及所有坐标均为毫米；板框包围盒左下为 `(0,0)`，Y 向上，+Z 是顶面。`outline` 为空时按宽高画矩形。`holes` 是多边形，`drills` 是 `[x,y,直径]`，没有时传 `[]`。
- `top`、`bottom` 是覆盖同一个 `[0,width] × [0,height]` 区域的内联 PNG，图像第一行对应最大 Y。**底图和底面位置均不预镜像**；从 -Z 看板自然会左右翻转。`placements` 的位置为中心，宽高是未旋转的外形，`rotation` 是从 +Z 看逆时针的度数，`side` 为 `top` 或 `bottom`。
- `fabView.setSide('iso'|'top'|'bottom')` 重新居中、适配板子并恢复一倍缩放；`fabView.highlight(refs)` 替换选中集合，传 `[]` 清空；`fabView.setWelded(refs)` 更新已完成位号。位置框未完成红色、已完成绿色；选中时优先显示黄色，悬停仅加粗并保留状态颜色。轻点当前面的位置框会先高亮，再通过 `fabPicked(ref)` 返回原始位号；拖动或双指缩放不算点选。包装数据 `welded` 可以预载已完成位号。
- `fabReady(true)` 表示两张纹理都已上传且实际渲染了一帧；建图、WebGL、纹理或着色器失败时为 `false`，运行中丢失上下文也会通知 `false`。静止时不持续重绘。

## 重建 three.min.js

从本目录在 PowerShell 执行，依赖只装在新建的临时目录。`viewer.js` 是手写源码，不参与打包。

```powershell
$assets = (Get-Location).Path
$tmp = New-Item -Type Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
Push-Location $tmp.FullName
try {
    npm.cmd install --prefix . --no-save --package-lock=false --no-audit --no-fund --registry=https://registry.npmjs.org three@0.187.0 polygon-clipping@0.15.7 robust-predicates@3.0.3 splaytree@3.2.4 esbuild@0.25.12
    if ($LASTEXITCODE) { throw 'npm install failed' }
    $env:FAB_ASSETS = $assets
    @'
const fs = require('node:fs'), path = require('node:path');
const file = name => path.join(process.env.FAB_ASSETS, name);
const license = fs.readFileSync(file('LICENSE.txt'), 'utf8').replaceAll('\r\n', '\n').trim();
require('esbuild').buildSync({
  stdin: { contents: "export * from 'three'; export { OrbitControls } from 'three/addons/controls/OrbitControls.js'; export { default as polygonClipping } from 'polygon-clipping';", resolveDir: process.cwd() },
  bundle: true, minify: true, format: 'iife', globalName: 'THREE', platform: 'browser',
  mainFields: ['module', 'main'], target: 'es2020', legalComments: 'inline',
  banner: { js: '/*!\n' + license + '\n*/' }, outfile: file('three.min.js'),
});
'@ | node
    if ($LASTEXITCODE) { throw 'esbuild failed' }
} finally { Pop-Location }
Get-FileHash (Join-Path $assets 'three.min.js') -Algorithm SHA256
```

该版本生成的 SHA-256（LF）：`D243B6010243D95E1E921D04EAC0AF4C89E2751DCABFED8EC72F89E68E4BEF7E`。升级前核对 [Three.js 发行包](https://www.npmjs.com/package/three/v/0.187.0) 内 `src/geometries/ExtrudeGeometry.js` 的端面顺序（底、顶、侧壁）和默认毫米 UV，并更新各库许可。裁剪库用于先从板框减去所有孔；否则与边界相交或彼此重叠的孔不满足端面三角剖分的输入条件。

回归时应断网直接打开导出的 HTML：至少试无孔光板及**带位置框**的双面板，两者都要等首帧成功。空板不会编译位置框着色器；遇到失败，检查控制台的 `Vertex` 和 `Fragment` 日志，而不只看 `Program`。用非对称图案和上下重合的不同位号校验镜像、拾取和高亮；坏 PNG 或禁用 WebGL 2 不应报就绪。
