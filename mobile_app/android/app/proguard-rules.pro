# 离线 OCR 只打包中文模型（见 build.gradle.kts 的 text-recognition-chinese）。
# google_mlkit_text_recognition 的原生代码里还按脚本名引用日文/韩文/天城文的
# Options 类，这些包没进 APK，R8 会报 missing class；运行时我们只用 chinese，
# 所以显式忽略。规则由 AGP 的 missing_rules.txt 生成。
-dontwarn com.google.mlkit.vision.text.devanagari.DevanagariTextRecognizerOptions$Builder
-dontwarn com.google.mlkit.vision.text.devanagari.DevanagariTextRecognizerOptions
-dontwarn com.google.mlkit.vision.text.japanese.JapaneseTextRecognizerOptions$Builder
-dontwarn com.google.mlkit.vision.text.japanese.JapaneseTextRecognizerOptions
-dontwarn com.google.mlkit.vision.text.korean.KoreanTextRecognizerOptions$Builder
-dontwarn com.google.mlkit.vision.text.korean.KoreanTextRecognizerOptions
