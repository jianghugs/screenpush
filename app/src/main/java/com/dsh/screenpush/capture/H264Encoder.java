package com.dsh.screenpush.capture;

import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;
import android.os.Handler;
import android.os.HandlerThread;
import android.util.Log;
import android.view.Surface;

import com.dsh.screenpush.Status;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;

/**
 * 纯 H.264 编码器：不持有 VirtualDisplay，也不接 MediaProjection。
 *
 * G1 架构下屏幕画面走 GlBridge 送到 {@link #getEncoderInputSurface()}，
 * 旋转时只需 release 本类再重建（VirtualDisplay 全程不动）。
 */
public class H264Encoder {

    public interface Callback {
        void onVideoFormat(byte[] sps, byte[] pps);
        void onVideoFrame(byte[] data, long ptsUs, boolean keyFrame);
        void onVideoError(String msg);
    }

    private final int width, height, fps, bitrate, dpi;
    private final Callback cb;

    private MediaCodec codec;
    private Surface inputSurface;
    private HandlerThread thread;
    private Handler handler;
    private volatile boolean running = false;
    private long firstPtsUs = -1;
    /** 最近一次启动失败的完整原因（含异常类名与首行消息），供上层透传到界面 */
    private volatile String lastError = "";

    public String getLastError() { return lastError; }

    public H264Encoder(int w, int h, int fps, int bitrate, int dpi, Callback cb) {
        this.width = w;
        this.height = h;
        this.fps = fps;
        this.bitrate = bitrate;
        this.dpi = dpi;
        this.cb = cb;
    }

    /** 编码器的输入面，交给 GlBridge 作为渲染目标 */
    public Surface getEncoderInputSurface() { return inputSurface; }

    public boolean start() {
        try {
            MediaFormat fmt = MediaFormat.createVideoFormat("video/avc", width, height);
            fmt.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface);
            fmt.setInteger(MediaFormat.KEY_BIT_RATE, bitrate);
            fmt.setInteger(MediaFormat.KEY_FRAME_RATE, fps);
            fmt.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, Math.max(1, Status.gop));
            fmt.setInteger(MediaFormat.KEY_BITRATE_MODE, MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR);
            fmt.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 0);

            codec = MediaCodec.createEncoderByType("video/avc");
            Log.i("DshScreen", "[cap] codec created " + width + "x" + height + "@" + fps
                    + " bitrate=" + bitrate + " dpi=" + dpi);
            codec.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
            inputSurface = codec.createInputSurface();
            codec.start();
            Log.i("DshScreen", "[cap] codec started, input surface ready " + width + "x" + height);

            running = true;
            thread = new HandlerThread("h264-drain");
            thread.start();
            handler = new Handler(thread.getLooper());
            handler.post(drainRunnable);
            return true;
        } catch (Throwable t) {
            String detail = t.getClass().getSimpleName() + ": " + t.getMessage();
            lastError = detail;
            Log.e("DshScreen", "[cap] start FAILED " + width + "x" + height + " -> " + detail, t);
            release();
            return false;
        }
    }

    private final Runnable drainRunnable = new Runnable() {
        @Override public void run() {
            drain();
            if (running && handler != null) handler.postDelayed(this, 5);
        }
    };

    private void drain() {
        if (codec == null) return;
        try {
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            while (true) {
                int idx = codec.dequeueOutputBuffer(info, 0);
                if (idx == MediaCodec.INFO_TRY_AGAIN_LATER) {
                    return;
                } else if (idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    MediaFormat of = codec.getOutputFormat();
                    byte[] csd0 = getBytes(of, "csd-0");
                    byte[] csd1 = getBytes(of, "csd-1");
                    byte[][] sp = splitSpsPps(csd0, csd1);
                    if (sp != null) cb.onVideoFormat(sp[0], sp[1]);
                } else if (idx >= 0) {
                    ByteBuffer buf = codec.getOutputBuffer(idx);
                    if (buf != null && info.size > 0) {
                        buf.position(info.offset);
                        buf.limit(info.offset + info.size);
                        byte[] payload = new byte[info.size];
                        buf.get(payload);
                        boolean cfg = (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0;
                        if (!cfg) {
                            if (firstPtsUs < 0) firstPtsUs = info.presentationTimeUs;
                            long pts = info.presentationTimeUs - firstPtsUs;
                            byte[] annexB = toAnnexB(payload);
                            boolean key = (info.flags & MediaCodec.BUFFER_FLAG_KEY_FRAME) != 0;
                            if (annexB != null && annexB.length > 0) cb.onVideoFrame(annexB, pts, key);
                        }
                    }
                    codec.releaseOutputBuffer(idx, false);
                } else {
                    return;
                }
            }
        } catch (Throwable t) {
            // release() 期间 codec 正在被 stop，这里抛的 IllegalStateException 是正常竞态，不算故障
            if (running) cb.onVideoError("视频编码异常 " + t.getClass().getSimpleName() + ": " + t.getMessage());
        }
    }

    private static byte[] getBytes(MediaFormat f, String key) {
        try {
            ByteBuffer b = f.getByteBuffer(key);
            if (b == null) return null;
            byte[] out = new byte[b.remaining()];
            b.get(out);
            return out;
        } catch (Throwable t) {
            return null;
        }
    }

    /** 从 csd 里拆出 SPS / PPS（去掉 start code） */
    private static byte[][] splitSpsPps(byte[] csd0, byte[] csd1) {
        try {
            java.util.List<byte[]> nals = new java.util.ArrayList<>();
            if (csd0 != null) nals.addAll(splitAnnexB(csd0));
            if (csd1 != null) nals.addAll(splitAnnexB(csd1));
            if (nals.isEmpty()) return null;
            byte[] sps = null, pps = null;
            for (byte[] n : nals) {
                if (n.length == 0) continue;
                int type = n[0] & 0x1f;
                if (type == 7 && sps == null) sps = n;
                else if (type == 8 && pps == null) pps = n;
            }
            if (sps == null) sps = nals.get(0);
            if (pps == null && nals.size() > 1) pps = nals.get(1);
            if (sps == null || pps == null) return null;
            // 库里的 removeHeader() 期望带 start code，所以这里补回 00 00 00 01
            return new byte[][]{withStartCode(sps), withStartCode(pps)};
        } catch (Throwable t) {
            return null;
        }
    }

    /** 按 00 00 00 01 / 00 00 01 切 NAL，返回不含 start code 的裸 NAL */
    private static java.util.List<byte[]> splitAnnexB(byte[] data) {
        java.util.List<byte[]> out = new java.util.ArrayList<>();
        int i = 0, n = data.length;
        int start = -1;
        while (i + 2 < n) {
            if (data[i] == 0 && data[i + 1] == 0 && data[i + 2] == 1) {
                if (start >= 0) {
                    int end = i;
                    // 去掉 NAL 前的 0 填充
                    while (end > start && data[end - 1] == 0) end--;
                    if (end > start) out.add(java.util.Arrays.copyOfRange(data, start, end));
                }
                start = i + 3;
                i = start;
            } else {
                i++;
            }
        }
        if (start >= 0 && start < n) out.add(java.util.Arrays.copyOfRange(data, start, n));
        return out;
    }

    private static byte[] withStartCode(byte[] nal) {
        byte[] out = new byte[nal.length + 4];
        out[0] = 0; out[1] = 0; out[2] = 0; out[3] = 1;
        System.arraycopy(nal, 0, out, 4, nal.length);
        return out;
    }

    /**
     * 推流库内部按 AnnexB（start code）解析 NAL，所以这里统一输出 AnnexB。
     * 设备若给的是 AVCC（4 字节长度前缀），转成 AnnexB。
     */
    private static byte[] toAnnexB(byte[] payload) {
        int n = payload.length;
        if (n >= 4 && payload[0] == 0 && payload[1] == 0 && payload[2] == 0 && payload[3] == 1) return payload;
        if (n >= 3 && payload[0] == 0 && payload[1] == 0 && payload[2] == 1) return payload;
        // 尝试按 AVCC 解析：连续 [len][nal]
        java.util.List<byte[]> nals = new java.util.ArrayList<>();
        int i = 0;
        boolean avcc = true;
        int guard = 0;
        while (i + 4 <= n) {
            int len = ((payload[i] & 0xff) << 24) | ((payload[i + 1] & 0xff) << 16)
                    | ((payload[i + 2] & 0xff) << 8) | (payload[i + 3] & 0xff);
            if (len <= 0 || i + 4 + len > n) { avcc = false; break; }
            nals.add(java.util.Arrays.copyOfRange(payload, i + 4, i + 4 + len));
            i += 4 + len;
            if (++guard > 64) { avcc = false; break; }
        }
        if (!avcc || nals.isEmpty() || i != n) {
            return withStartCode(payload);   // 单个裸 NAL
        }
        ByteArrayOutputStream bos = new ByteArrayOutputStream(n + 8 * nals.size());
        for (byte[] nal : nals) {
            bos.write(0); bos.write(0); bos.write(0); bos.write(1);
            bos.write(nal, 0, nal.length);
        }
        return bos.toByteArray();
    }

    public void requestKeyFrame() {
        try {
            if (codec != null) {
                android.os.Bundle b = new android.os.Bundle();
                b.putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0);
                codec.setParameters(b);
            }
        } catch (Throwable ignored) { }
    }
    public void release() {
        running = false;
        Handler h = handler;
        HandlerThread t = thread;
        handler = null;
        thread = null;
        try { if (h != null) h.removeCallbacksAndMessages(null); } catch (Throwable ignored) { }
        if (t != null) {
            try { t.quitSafely(); } catch (Throwable ignored) { }
            // 等 drain 线程真正退出，否则它的 dequeueOutputBuffer 会撞上下面的 codec.stop()
            if (t != Thread.currentThread()) {
                try { t.join(500); } catch (InterruptedException ignored) { }
            }
        }
        try { if (codec != null) codec.stop(); } catch (Throwable ignored) { }
        try { if (codec != null) codec.release(); } catch (Throwable ignored) { }
        codec = null;
        try { if (inputSurface != null) inputSurface.release(); } catch (Throwable ignored) { }
        inputSurface = null;
    }
}
