package com.dsh.screenpush.capture;

import android.media.MediaCodec;

import com.pedro.common.ConnectChecker;
import com.pedro.rtmp.rtmp.RtmpClient;

import java.nio.ByteBuffer;
import java.util.ArrayDeque;

/**
 * 推流层：直接用 RootEncoder 低层 RtmpClient（只负责协议+发送），
 * 采集与编码由我们自己控制，于是旋转时可以保留 RTMP 会话。
 */
public class RtmpPublisher {

    public interface Listener {
        void onStarted(String url);
        void onConnected();
        void onFailed(String reason);
        void onDisconnected();
        void onBitrate(long bps);
    }

    private RtmpClient client;
    private final Listener listener;
    private final ArrayDeque<Object[]> videoQueue = new ArrayDeque<>();
    private final ArrayDeque<byte[]> audioQueue = new ArrayDeque<>();
    private volatile boolean connected = false;
    private volatile boolean stopping = false;

    private byte[] sps, pps;
    private int width, height, fps;
    private int sentFrames, sentAudio, sentErrors, audioErrors;

    public RtmpPublisher(Listener l) {
        this.listener = l;
    }

    private final ConnectChecker checker = new ConnectChecker() {
        @Override public void onConnectionStarted(String url) {
            if (listener != null) listener.onStarted(url);
        }
        @Override public void onConnectionSuccess() {
            // 关键：SPS/PPS 必须在 publish 之后、第一帧之前写进去，否则对方解不出分辨率
            applyVideoFormat();
            connected = true;
            flushPending();
            if (listener != null) listener.onConnected();
        }
        @Override public void onConnectionFailed(String reason) {
            connected = false;
            if (listener != null) listener.onFailed(reason);
        }
        @Override public void onDisconnect() {
            connected = false;
            if (stopping) return;
            if (listener != null) listener.onDisconnected();
        }
        @Override public void onAuthError() {
            if (listener != null) listener.onFailed("auth error");
        }
        @Override public void onAuthSuccess() { }
        @Override public void onNewBitrate(long bitrate) {
            if (listener != null) listener.onBitrate(bitrate);
        }
    };

    public void prepare(int w, int h, int fps, int sampleRate, boolean stereo) {
        this.width = w;
        this.height = h;
        this.fps = fps;
        if (client == null) {
            client = new RtmpClient(checker);
            client.setLogs(false);
            client.setReTries(0);
        }
        try {
            client.setVideoResolution(w, h);
            client.setFps(fps);
            client.setAudioInfo(sampleRate, stereo);
        } catch (Throwable ignored) { }
    }

    public void connect(String url) {
        stopping = false;
        if (client == null) client = new RtmpClient(checker);
        try {
            client.connect(url);
        } catch (Throwable t) {
            if (listener != null) listener.onFailed(t.getClass().getSimpleName() + ": " + t.getMessage());
        }
    }

    public boolean isConnected() { return connected; }

    /** 旋转后画面尺寸变了：更新 FLV 头里的分辨率与 SPS/PPS，不需要断流 */
    public void onVideoFormat(byte[] sps, byte[] pps, int w, int h) {
        this.sps = sps;
        this.pps = pps;
        this.width = w;
        this.height = h;
        if (connected) applyVideoFormat();
    }

    private void applyVideoFormat() {
        if (client == null) return;
        try {
            client.setVideoResolution(width, height);
            client.setFps(fps);
            if (sps != null && pps != null) {
                client.setVideoInfo(ByteBuffer.wrap(sps), ByteBuffer.wrap(pps), null);
            }
        } catch (Throwable ignored) { }
    }

    public void sendVideo(byte[] data, long ptsUs, boolean keyFrame) {
        synchronized (videoQueue) {
            if (!connected) {
                if (videoQueue.size() > 60) videoQueue.pollFirst();
                videoQueue.addLast(new Object[]{data, ptsUs, keyFrame});
                return;
            }
        }
        pushVideo(data, ptsUs, keyFrame);
    }

    public void sendAudio(byte[] data, long ptsUs) {
        synchronized (audioQueue) {
            if (!connected) {
                if (audioQueue.size() > 120) audioQueue.pollFirst();
                audioQueue.addLast(data);
                return;
            }
        }
        pushAudio(data, ptsUs);
    }

    private void flushPending() {
        // 只补发最近的关键帧起，避免连上瞬间涌入大量旧帧
        synchronized (videoQueue) {
            Object[] firstKey = null;
            int si = 0, idx = 0;
            for (Object[] it : videoQueue) {
                if (Boolean.TRUE.equals(it[2])) { firstKey = it; si = idx; }
                idx++;
            }
            if (firstKey != null) {
                int i = 0;
                for (Object[] it : videoQueue) {
                    if (i >= si) pushVideo((byte[]) it[0], (Long) it[1], (Boolean) it[2]);
                    i++;
                }
            }
            videoQueue.clear();
        }
        synchronized (audioQueue) {
            audioQueue.clear();
        }
    }

    private void pushVideo(byte[] data, long ptsUs, boolean keyFrame) {
        if (client == null) return;
        try {
            MediaCodec.BufferInfo bi = new MediaCodec.BufferInfo();
            bi.set(0, data.length, ptsUs, keyFrame ? MediaCodec.BUFFER_FLAG_KEY_FRAME : 0);
            client.sendVideo(ByteBuffer.wrap(data), bi);
            sentFrames++;
            if (sentFrames == 1) {
                android.util.Log.i("RtmpPush", "first video frame len=" + data.length
                        + " pts=" + ptsUs + " key=" + keyFrame);
            }
        } catch (Throwable t) {
            if (sentErrors++ < 6) android.util.Log.e("RtmpPush", "sendVideo error #" + sentErrors, t);
        }
    }

    private void pushAudio(byte[] data, long ptsUs) {
        if (client == null) return;
        try {
            MediaCodec.BufferInfo bi = new MediaCodec.BufferInfo();
            bi.set(0, data.length, ptsUs, MediaCodec.BUFFER_FLAG_KEY_FRAME);
            client.sendAudio(ByteBuffer.wrap(data), bi);
            sentAudio++;
            if (sentAudio == 1) {
                android.util.Log.i("RtmpPush", "first audio frame len=" + data.length);
            }
        } catch (Throwable t) {
            if (audioErrors++ < 6) android.util.Log.e("RtmpPush", "sendAudio error #" + audioErrors, t);
        }
    }

    public void disconnect() {
        stopping = true;
        connected = false;
        synchronized (videoQueue) { videoQueue.clear(); }
        synchronized (audioQueue) { audioQueue.clear(); }
        try { if (client != null) client.disconnect(); } catch (Throwable ignored) { }
        client = null;
    }
}
