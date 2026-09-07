package com.example.voiceassistant

import android.content.Context
import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import java.io.File
import java.io.FileOutputStream
import java.nio.FloatBuffer

class WakeWordDetector(context: Context) {
    private val ortEnv = OrtEnvironment.getEnvironment()
    
    private val melSession: OrtSession
    private val embedSession: OrtSession
    private val wwSession: OrtSession
    
    private val frameBuffer = mutableListOf<FloatArray>()
    private val embeddingBuffer = mutableListOf<FloatArray>()
    
    // Audio buffer to hold 1760 samples (1280 new + 480 overlap for STFT)
    private val audioBuffer = ShortArray(1760)
    private var isAudioBufferFilled = false
    
    init {
        val sessionOptions = OrtSession.SessionOptions().apply {
            setIntraOpNumThreads(1)
            setExecutionMode(OrtSession.SessionOptions.ExecutionMode.SEQUENTIAL)
        }
        melSession = ortEnv.createSession(copyAssetToCache(context, "melspectrogram.onnx"), sessionOptions)
        embedSession = ortEnv.createSession(copyAssetToCache(context, "embedding_model.onnx"), sessionOptions)
        wwSession = ortEnv.createSession(copyAssetToCache(context, "hey_jarvis_v0.1.onnx"), sessionOptions)
    }
    
    private fun copyAssetToCache(context: Context, filename: String): String {
        val file = File(context.cacheDir, filename)
        if (!file.exists()) {
            context.assets.open(filename).use { inputStream ->
                FileOutputStream(file).use { outputStream ->
                    val buffer = ByteArray(4 * 1024)
                    var read: Int
                    while (inputStream.read(buffer).also { read = it } != -1) {
                        outputStream.write(buffer, 0, read)
                    }
                    outputStream.flush()
                }
            }
        }
        return file.absolutePath
    }
    
    fun reset() {
        frameBuffer.clear()
        embeddingBuffer.clear()
        for (i in audioBuffer.indices) {
            audioBuffer[i] = 0
        }
        isAudioBufferFilled = false
    }
    
    fun processChunk(pcmChunk: ShortArray): Float? {
        if (pcmChunk.size != 1280) {
            return null
        }
        
        // 0. Update sliding audio buffer
        System.arraycopy(audioBuffer, 1280, audioBuffer, 0, 480)
        System.arraycopy(pcmChunk, 0, audioBuffer, 480, 1280)
        
        if (!isAudioBufferFilled) {
            // Wait until we have processed enough chunks to actually have real audio in the overlap region
            // But realistically, padding with 0s for the first chunk is fine.
            isAudioBufferFilled = true
        }
        
        // 1. Melspectrogram (runs on 1760 samples -> outputs 8 frames)
        val floatChunk = FloatArray(1760) { audioBuffer[it].toFloat() }
        val melInputTensor = OnnxTensor.createTensor(ortEnv, FloatBuffer.wrap(floatChunk), longArrayOf(1, 1760))
        
        val melResult = melSession.run(mapOf("input" to melInputTensor))
        val melOutputTensor = melResult[0] as OnnxTensor
        val melOutputFloatBuffer = melOutputTensor.floatBuffer
        
        val frame = FloatArray(melOutputFloatBuffer.remaining())
        melOutputFloatBuffer.get(frame)
        melResult.close()
        melInputTensor.close()
        
        // 2. Extract and Transform the 8 frames
        // frame.size should be 256 (8 frames * 32 features)
        val numFrames = frame.size / 32
        
        for (fIdx in 0 until numFrames) {
            val singleFrame = FloatArray(32)
            System.arraycopy(frame, fIdx * 32, singleFrame, 0, 32)
            
            for (i in singleFrame.indices) {
                singleFrame[i] = (singleFrame[i] / 10.0f) + 2.0f
            }
            
            frameBuffer.add(singleFrame)
            if (frameBuffer.size > 76) {
                frameBuffer.removeAt(0)
            }
        }
        
        if (frameBuffer.size < 76) {
            return null
        }
        
        // 3. Run embedding model ONCE per 1280 chunk
        val framesFlat = FloatArray(76 * 32)
        var offset = 0
        for (f in frameBuffer) {
            System.arraycopy(f, 0, framesFlat, offset, 32)
            offset += 32
        }
        
        val embedInputTensor = OnnxTensor.createTensor(ortEnv, FloatBuffer.wrap(framesFlat), longArrayOf(1, 76, 32, 1))
        val embedResult = embedSession.run(mapOf("input_1" to embedInputTensor))
        val embedOutputTensor = embedResult[0] as OnnxTensor
        
        val embedding = FloatArray(96)
        embedOutputTensor.floatBuffer.get(embedding)
        embedResult.close()
        embedInputTensor.close()
        
        // 4. Push to embedding buffer (ONCE per chunk)
        embeddingBuffer.add(embedding)
        if (embeddingBuffer.size > 16) {
            embeddingBuffer.removeAt(0)
        }
        
        if (embeddingBuffer.size < 16) {
            return null
        }
        
        // 5. Run wake word model ONCE per 1280 chunk
        val embedsFlat = FloatArray(16 * 96)
        var embOffset = 0
        for (e in embeddingBuffer) {
            System.arraycopy(e, 0, embedsFlat, embOffset, 96)
            embOffset += 96
        }
        
        val wwInputTensor = OnnxTensor.createTensor(ortEnv, FloatBuffer.wrap(embedsFlat), longArrayOf(1, 16, 96))
        val wwResult = wwSession.run(mapOf("x.1" to wwInputTensor))
        val wwOutputTensor = wwResult[0] as OnnxTensor
        
        val score = wwOutputTensor.floatBuffer.get()
        
        wwResult.close()
        wwInputTensor.close()
        
        return score
    }
    

    
    fun close() {
        melSession.close()
        embedSession.close()
        wwSession.close()
        ortEnv.close()
    }
}