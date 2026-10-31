import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/pair_uri.dart';

/// 拼一张符合两端约定的二维码载荷。
String qr(String host, String code, {String? v = '1'}) {
  final params = <String>[
    'host=${Uri.encodeComponent(host)}',
    'code=$code',
    if (v != null) 'v=$v',
  ];
  return 'stockloc://pair?${params.join('&')}';
}

void main() {
  test('http origin：地址与码都对', () {
    final result = parsePairUri(qr('http://stockloc.local:8760', '482913'));
    expect(result.isPair, isTrue);
    expect(result.target,
        const PairTarget(baseUrl: 'http://stockloc.local:8760', code: '482913'));
    expect(result.message, isNull);
  });

  test('https origin（没有端口）', () {
    final result = parsePairUri(qr('https://box.example.com', '000001'));
    expect(result.target,
        const PairTarget(baseUrl: 'https://box.example.com', code: '000001'));
  });

  test('scheme 与 host 大小写不敏感', () {
    final raw = 'STOCKLOC://PAIR?host=http%3A%2F%2F10.0.0.5%3A8760&code=123456&v=1';
    expect(parsePairUri(raw).target?.baseUrl, 'http://10.0.0.5:8760');
  });

  test('缺 code → 码不合法', () {
    final result = parsePairUri('stockloc://pair?host=http%3A%2F%2Fa%3A8760&v=1');
    expect(result.target, isNull);
    expect(result.problem, PairProblem.code);
    expect(result.message, contains('6 位数字'));
  });

  test('码含字母 → 码不合法', () {
    expect(parsePairUri(qr('http://a:8760', '48a913')).problem,
        PairProblem.code);
  });

  test('码不是 6 位（5 位 / 7 位）→ 码不合法', () {
    expect(parsePairUri(qr('http://a:8760', '48291')).problem,
        PairProblem.code);
    expect(parsePairUri(qr('http://a:8760', '4829130')).problem,
        PairProblem.code);
  });

  test('v=2 → 版本不支持', () {
    final result = parsePairUri(qr('http://a:8760', '482913', v: '2'));
    expect(result.target, isNull);
    expect(result.problem, PairProblem.version);
    expect(result.message, '二维码版本不支持，请升级 App');
  });

  test('没有 v → 按版本不支持处理', () {
    expect(parsePairUri(qr('http://a:8760', '482913', v: null)).problem,
        PairProblem.version);
  });

  test('scheme 不是 stockloc → 无关二维码（不提示）', () {
    final result = parsePairUri('https://pair?host=http%3A%2F%2Fa%3A8760&code=482913&v=1');
    expect(result.problem, PairProblem.notPair);
    expect(result.message, isNull);
  });

  test('host 不是 pair → 无关二维码（不提示）', () {
    final result = parsePairUri(
        'stockloc://other?host=http%3A%2F%2Fa%3A8760&code=482913&v=1');
    expect(result.problem, PairProblem.notPair);
    expect(result.message, isNull);
  });

  test('host 参数没有 scheme → 地址不合法', () {
    final result = parsePairUri(qr('stockloc.local:8760', '482913'));
    expect(result.target, isNull);
    expect(result.problem, PairProblem.host);
    expect(result.message, contains('地址'));
  });

  test('host 带路径 → 去掉路径只留 origin', () {
    final result = parsePairUri(qr('http://10.0.0.5:8760/some/path?x=1', '482913'));
    expect(result.target?.baseUrl, 'http://10.0.0.5:8760');
  });

  test('host 有结尾斜杠 → origin 归一化', () {
    expect(parsePairUri(qr('http://10.0.0.5:8760/', '482913')).target?.baseUrl,
        'http://10.0.0.5:8760');
  });

  test('多余参数 → 照样配对', () {
    final raw =
        'stockloc://pair?host=http%3A%2F%2Fa%3A8760&code=482913&v=1&extra=1&ts=99';
    expect(parsePairUri(raw).target,
        const PairTarget(baseUrl: 'http://a:8760', code: '482913'));
  });

  test('超长文本 → 无关二维码，不崩', () {
    final raw = 'stockloc://pair?host=http%3A%2F%2Fa%3A8760&code=482913&v=1'
        '&pad=${'x' * 4000}';
    expect(parsePairUri(raw).problem, PairProblem.notPair);
  });

  test('普通文本 / 空串 / 坏转义 → 无关二维码', () {
    expect(parsePairUri('hello world').problem, PairProblem.notPair);
    expect(parsePairUri('   ').problem, PairProblem.notPair);
    expect(parsePairUri('https://example.com/pair?code=1').problem,
        PairProblem.notPair);
    expect(parsePairUri('stockloc://pair?host=%E0%A4%A&code=482913&v=1').problem,
        PairProblem.notPair);
  });

  test('code 里带了百分号编码的数字也算数字', () {
    expect(parsePairUri(qr('http://a:8760', '482913')).target?.code, '482913');
    expect(
      parsePairUri('stockloc://pair?host=http%3A%2F%2Fa%3A8760&code=%34%38%32%39%31%33&v=1')
          .target
          ?.code,
      '482913',
    );
  });
}
