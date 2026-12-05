# Release build shrinking rules (R8).

# ONNX Runtime (wake word) calls into these Java classes from native code (JNI),
# so R8 must not rename or remove them.
-keep class ai.onnxruntime.** { *; }

# Strip verbose/debug/info logging from release builds. Warnings and errors are kept.
# (Belt and braces: personal data is not logged at any level, see CallScreeningServiceImpl.)
-assumenosideeffects class android.util.Log {
    public static int v(...);
    public static int d(...);
    public static int i(...);
}
