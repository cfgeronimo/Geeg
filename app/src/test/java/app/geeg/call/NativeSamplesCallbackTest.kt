package app.geeg.call

import org.junit.Assert.assertEquals
import org.junit.Test

class NativeSamplesCallbackTest {
    @Test
    fun hasTheMethodSherpaOnnxCallsFromNativeCode() {
        val callback = nativeSamplesCallback { it.size }
        val method = callback.javaClass.getMethod("invoke", FloatArray::class.java)
        assertEquals(Integer::class.java, method.returnType)
        assertEquals(3, method.invoke(callback, floatArrayOf(1f, 2f, 3f)))
    }
}
