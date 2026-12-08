package it.prezzismart.brainstorm.audio

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.Context
import java.nio.FloatBuffer
import java.nio.LongBuffer

/**
 * Silero VAD v5 (ONNX, 16 kHz) — rileva inizio/fine parola su frame da 512 campioni (32 ms).
 *
 * L'interfaccia del modello v5 e': input [1, 512] float32, sr int64, state [2,1,128]
 * con output probabilita' [1,1] e stato nuovo. I nomi dei nodi vengono risolti a runtime
 * per robustezza tra release diverse del modello.
 */
class VadEngine(context: Context) : AutoCloseable {
    companion object {
        const val SAMPLE_RATE = 16_000
        const val WINDOW_SAMPLES = 512
        private const val STATE_SIZE = 2 * 128
    }

    private val env: OrtEnvironment = OrtEnvironment.getEnvironment()
    private val session: OrtSession
    private val inputName: String
    private val srName: String?
    private val stateName: String?
    private val outputName: String
    private val stateOutName: String?

    private val floatBuf = FloatBuffer.allocate(WINDOW_SAMPLES)
    private val stateBuf = FloatBuffer.allocate(STATE_SIZE)
    private val srBuf = LongBuffer.allocate(1)
    private var stateTensor: OnnxTensor? = null
    private var inputTensor: OnnxTensor? = null

    init {
        val model = context.assets.open("silero_vad.onnx").use { it.readBytes() }
        session = env.createSession(model, OrtSession.SessionOptions().apply {
            setIntraOpNumThreads(1)
        })
        val inNames = session.inputNames.toList()
        inputName = inNames.first { it.contains("input") }
        srName = inNames.firstOrNull { it == "sr" || it.contains("sample") }
        stateName = inNames.firstOrNull { it.contains("state") }
        val outNames = session.outputNames.toList()
        outputName = outNames.first { it.contains("output") }
        stateOutName = outNames.firstOrNull { it.contains("state") }
    }

    /**
     * Azzera lo stato ricorrente: da chiamare tra un'utteranza e l'altra.
     * VA CHIAMATO SOLO DAL THREAD CHE ESEGUE probability() (il registratore):
     * close() su un tensor in uso al run() ONNX mandava in crash il thread
     * audio (finding #3).
     */
    fun resetState() {
        stateBuf.clear()
        stateBuf.put(FloatArray(STATE_SIZE))
        stateBuf.rewind()
        stateTensor?.close()
        stateTensor = stateName?.let {
            OnnxTensor.createTensor(env, stateBuf, longArrayOf(2, 1, 128))
        }
    }

    /**
     * Probabilita' che il frame (512 campioni PCM16 a 16 kHz) contenga voce, in [0, 1].
     */
    fun probability(pcm16: ShortArray): Float {
        require(pcm16.size == WINDOW_SAMPLES) { "frame deve essere $WINDOW_SAMPLES campioni" }
        if (stateTensor == null && stateName != null) resetState()

        floatBuf.clear()
        for (s in pcm16) floatBuf.put(s / 32768f)
        floatBuf.rewind()
        inputTensor?.close()
        inputTensor = OnnxTensor.createTensor(env, floatBuf, longArrayOf(1, WINDOW_SAMPLES.toLong()))

        val inputs = HashMap<String, OnnxTensor>()
        inputs[inputName] = inputTensor!!
        srName?.let { name ->
            srBuf.clear()
            srBuf.put(SAMPLE_RATE.toLong())
            srBuf.rewind()
            // Il modello vuole sr come SCALARE (shape []), non un array
            inputs[name] = OnnxTensor.createTensor(env, srBuf, longArrayOf())
        }
        stateName?.let { name -> stateTensor?.let { inputs[name] = it } }

        return try {
            session.run(inputs).use { result ->
                @Suppress("UNCHECKED_CAST")
                val out = ((result.get(outputName).orElseThrow()).getValue() as Array<FloatArray>)[0][0]
                // aggiorna lo stato ricorrente per il frame successivo
                stateOutName?.let { name ->
                    @Suppress("UNCHECKED_CAST")
                    val arr = (result.get(name).orElseThrow()).getValue() as Array<Array<FloatArray>>
                    stateBuf.clear()
                    for (layer in arr) for (row in layer) for (v in row) stateBuf.put(v)
                    stateBuf.rewind()
                    stateTensor?.close()
                    stateTensor = OnnxTensor.createTensor(env, stateBuf, longArrayOf(2, 1, 128))
                }
                out
            }
        } finally {
            // chiudi i tensori sr temporanei creati in questo run
            inputs.forEach { (k, v) ->
                if (k != inputName && k != stateName) v.close()
            }
        }
    }

    override fun close() {
        inputTensor?.close()
        stateTensor?.close()
        session.close()
    }
}
