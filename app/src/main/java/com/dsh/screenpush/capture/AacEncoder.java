package com.dsh.screenpush.capture;

import android.annotation.TargetApi;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioPlaybackCaptureConfiguration;
import android.media.AudioRecord;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;
import android.media.projection.MediaProjection;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;

import java.nio.ByteBuffer;

/**
 * 自研音频采集：内部声音走 AudioPlaybackCapture（Android 10+），麦克风走普通 AudioRecord，
 * 再交给 MediaCodec 编 AAC。旋转时不需要动它（音频与画面尺寸无关）。
 */
public class AacEncoder {

    public static final int MODE_INTERNAL = 0;
    public static final int MODE_MIC = 1;

    public interface Callback {
        void onAudioFrame(byte[] data, long ptsUs);
        void onAudioError(String msg);
    }

    private final MediaProjection projection;
    private final int mode;
    private final int sampleRate;
    private final boolean stereo;
    private final int bitrate;
    private final Callback cb;

    private AudioRecord record;
    private MediaCodec codec;
    private Thread readThread;
    private HandlerThread encThread;
    private Handler encHandler;
    private volatile boolean running = false;
    private long firstPtsUs = -1;
    private long samplesRead = 0;

    public AacEncoder(MediaProjection p, int mode, int sampleRate, boolean stereo, int bitrate, Callback cb) {
        this.projection = p;
        this.mode = mode;
        this.sampleRate = sampleRate;
        this.stereo = stereo;
        this.bitrate = bitrate;
        this.cb = cb;
    }

    @TargetApi(Build.VERSION_CODES.Q)
    public boolean start() {
        try {
            int channelMask = stereo ? AudioFormat.CHANNEL_IN_STEREO : AudioFormat.CHANNEL_IN_MONO;
            int minBuf = AudioRecord.getMinBufferSize(sampleRate, channelMask, AudioFormat.ENCODING_PCM_16BIT);
            int bufSize = Math.max(minBuf * 4, 44100);

            AudioRecord.Builder rb = new AudioRecord.Builder()
                    .setAudioFormat(new AudioFormat.Builder()
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setSampleRate(sampleRate)
                            .setChannelMask(channelMask)
                            .build())
                    .setBufferSizeInBytes(bufSize);

            if (mode == MODE_INTERNAL) {
                if (projection == null) {
                    cb.onAudioError("内部声音需要录屏授权（projection 为空）");
                    return false;
                }
                AudioPlaybackCaptureConfiguration conf =
                        new AudioPlaybackCaptureConfiguration.Builder(projection)
                                .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                                .addMatchingUsage(AudioAttributes.USAGE_GAME)
                                .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                                .build();
                rb.setAudioPlaybackCaptureConfig(conf);
            }

            record = rb.build();
            if (record.getState() != AudioRecord.STATE_INITIALIZED) {
                cb.onAudioError("AudioRecord 初始化失败（state=" + record.getState() + "）");
                release();
                return false;
            }

            MediaFormat fmt = MediaFormat.createAudioFormat("audio/mp4a-latm", sampleRate, stereo ? 2 : 1);
            fmt.setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC);
            fmt.setInteger(MediaFormat.KEY_BIT_RATE, bitrate);
            fmt.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384);

            codec = MediaCodec.createEncoderByType("audio/mp4a-latm");
            codec.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
            codec.start();

            running = true;
            record.startRecording();

            encThread = new HandlerThread("aac-drain");
            encThread.start();
            encHandler = new Handler(encThread.getLooper());
            encHandler.post(drainRunnable);

            readThread = new Thread(new Runnable() {
                @Override public void run() { readLoop(); }
            }, "aac-read");
            readThread.start();
            return true;
        } catch (Throwable t) {
            cb.onAudioError("音频采集启动失败 " + t.getClass().getSimpleName() + ": " + t.getMessage());
            release();
            return false;
        }
    }

    private void readLoop() {
        final AudioRecord rec = record;
        final MediaCodec enc = codec;
        if (rec == null || enc == null) return;
        int bytesPerSample = 2 * (stereo ? 2 : 1);
        byte[] buf = new byte[4096];
        while (running) {
            try {
                int n = rec.read(buf, 0, buf.length);
                if (n <= 0) continue;
                int idx = enc.dequeueInputBuffer(10000);
                if (idx >= 0) {
                    ByteBuffer ib = enc.getInputBuffer(idx);
                    if (ib != null) {
                        ib.clear();
                        ib.put(buf, 0, n);
                        long pts = samplesRead * 1000000L / sampleRate;
                        samplesRead += n / bytesPerSample;
                        enc.queueInputBuffer(idx, 0, n, pts, 0);
                    } else {
                        enc.queueInputBuffer(idx, 0, 0, 0, 0);
                    }
                }
            } catch (Throwable t) {
                if (running) cb.onAudioError("音频读取异常 " + t.getClass().getSimpleName() + ": " + t.getMessage());
                return;
            }
        }
    }

    private final Runnable drainRunnable = new Runnable() {
        @Override public void run() {
            drain();
            if (running && encHandler != null) encHandler.postDelayed(this, 5);
        }
    };

    private void drain() {
        if (codec == null) return;
        try {
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            while (true) {
                int idx = codec.dequeueOutputBuffer(info, 0);
                if (idx == MediaCodec.INFO_TRY_AGAIN_LATER) return;
                if (idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) continue;
                if (idx >= 0) {
                    ByteBuffer buf = codec.getOutputBuffer(idx);
                    if (buf != null && info.size > 0 && (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) == 0) {
                        buf.position(info.offset);
                        buf.limit(info.offset + info.size);
                        byte[] out = new byte[info.size];
                        buf.get(out);
                        if (firstPtsUs < 0) firstPtsUs = info.presentationTimeUs;
                        cb.onAudioFrame(out, info.presentationTimeUs - firstPtsUs);
                    }
                    codec.releaseOutputBuffer(idx, false);
                } else {
                    return;
                }
            }
        } catch (Throwable t) {
            if (running) cb.onAudioError("音频编码异常 " + t.getClass().getSimpleName() + ": " + t.getMessage());
        }
    }

    public void release() {
        running = false;
        // 1) 先停止录音（打断 readLoop 里阻塞的 read），再 join 读线程/编码线程——顺序反了会在 release 后还去动 codec
        try {
            if (record != null && record.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) record.stop();
        } catch (Throwable ignored) { }
        final Thread rt = readThread;
        readThread = null;
        if (rt != null && rt != Thread.currentThread()) {
            try { rt.join(300); } catch (Throwable ignored) { }
        }
        try { if (encHandler != null) encHandler.removeCallbacksAndMessages(null); } catch (Throwable ignored) { }
        final HandlerThread et = encThread;
        encThread = null;
        encHandler = null;
        if (et != null) {
            try { et.quitSafely(); } catch (Throwable ignored) { }
            try { et.join(200); } catch (Throwable ignored) { }
        }
        // 2) 线程退出（或已尽力）后再释放 codec / AudioRecord
        final MediaCodec c = codec;
        codec = null;
        try { if (c != null) c.stop(); } catch (Throwable ignored) { }
        try { if (c != null) c.release(); } catch (Throwable ignored) { }
        final AudioRecord r = record;
        record = null;
        try { if (r != null) r.stop(); } catch (Throwable ignored) { }
        try { if (r != null) r.release(); } catch (Throwable ignored) { }
    }
}
