/// 焊接 HTML 的来源：系统文件选择器 / 局域网直连电脑。
///
/// 取舍（也写在 README 和设置页说明里）：
/// - **文件选择器**是现在唯一能用的路径。手机拿到 `data/exports/*.html` 后
///   选一次即可，文件会复制到应用私有目录，之后不依赖原位置。
/// - **局域网直连**按 `GET /api/weld/exports`（列表）和
///   `GET /api/weld/exports/<文件名>`（内容）实现，沿用已有的配对 token。
///   当前电脑端（≤1.1.0）没有这两个接口，请求会 404；这时提示用户改走文件选择器。
///   接口一旦补上，App 不用改。
library;

import 'dart:convert';
import 'dart:io';

import 'package:file_selector/file_selector.dart';

import '../api.dart';

/// 电脑上的一份导出文件。
class WeldRemoteExport {
  const WeldRemoteExport({required this.name, required this.size});

  final String name;
  final int size;
}

/// 系统文件选择器：只选 .html / .htm。
Future<String?> pickWeldHtml() async {
  const group = XTypeGroup(
    label: '立创焊接 HTML',
    extensions: ['html', 'htm'],
    mimeTypes: ['text/html'],
    uniformTypeIdentifiers: ['public.html'],
  );
  final file = await openFile(acceptedTypeGroups: const [group]);
  return file?.path;
}

/// `GET /api/weld/exports`；没有这个接口时抛 [ApiException]（通常是 404）。
Future<List<WeldRemoteExport>> listPcExports(ApiClient api) async =>
    exportsFromJson(await api.getJson('/api/weld/exports'));

List<WeldRemoteExport> exportsFromJson(Map<String, dynamic> json) {
  final items = json['exports'];
  if (items is! List) return const [];
  return [
    for (final item in items)
      if (item is Map)
        WeldRemoteExport(
          name: '${item['name'] ?? ''}',
          size: item['size'] is num ? (item['size'] as num).toInt() : 0,
        ),
  ];
}

/// 把电脑上的一份导出文件下到 [target]（覆盖）。
Future<File> downloadPcExport(ApiClient api, String name, File target) async {
  if (name.isEmpty || name.contains('/') || name.contains('\\')) {
    throw ArgumentError('文件名不对');
  }
  final bytes = await api.getBytes(
    '/api/weld/exports/${Uri.encodeComponent(name)}',
  );
  await target.parent.create(recursive: true);
  await target.writeAsBytes(bytes, flush: true);
  return target;
}

/// 服务端没这个接口时给用户的话（不是网络故障）。
String exportApiMissingMessage(ApiException error) {
  if (error.status == 404) {
    return '电脑端还没有开放导出文件（当前 PC 版本没有 /api/weld/exports）。\n'
        '请先在电脑上把 HTML 传到手机，再用「从本机文件导入」。';
  }
  return '取文件失败：${error.message}';
}

/// 电脑返回的 JSON 里 `exports` 的解析（给测试用，不依赖网络）。
List<WeldRemoteExport> parseExports(String text) {
  final decoded = jsonDecode(text);
  return decoded is Map<String, dynamic> ? exportsFromJson(decoded) : const [];
}
