package com.dsh.screenpush.capture;

import android.content.Context;
import android.graphics.ImageFormat;
import android.hardware.camera2.CameraAccessException;
import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.hardware.camera2.params.StreamConfigurationMap;
import android.hardware.display.DisplayManager;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.Image;
import android.media.ImageReader;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;
import android.media.MediaRecorder;
import android.os.Handler;
import android.os.HandlerThread;
import android.util.Range;
import android.util.Size;
import android.view.Display;
import android.view.Surface;

import com.dsh.screenpush.Status;

import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;

/**
 * 摄像头推流管线：Camera2 → ImageReader(YUV_420_888) → CPU 旋转 → NV12 → MediaCodec(ByteBuffer 输入) → RTMP。
 *
 * 为什么不用 Surface 输入 + GL：本机（MTK）上 OpenGlView/EGL 桥出来的帧是黑的（实测 YAVG≈16），
 * 改成 CPU 直喂 YUV 后方向可控、也不依赖 GL。
 *
 * 旋转：后置 rot = (sensor - display + 360) % 360；前置 rot = (sensor + display) % 360。
 * 90/270 时输出宽高互换；画面随手机方向变化时由 CameraStreamer 重建整条管线。
 */
public class CamPipeline {

    private static final String TAG = "DshCam";

    public interface Listener {
        void onState(String state, String error);
        void onSize(int w, int h, int fps);
        void onAudioState(String text);
        void onBitrate(long bps);
        void onConnected();
        /** 当前画面的顺时针旋转角（0/90/180/270），界面用它转预览 */
        void onRotation(int degrees);
    }

    private final Context ctx;
    private final Listener listener;
    private final Handler main = new Handler(android.os.Looper.getMainLooper());

    private HandlerThread camThread;
    private Handler camHandler;

    private CameraDevice device;
    private CameraCaptureSession session;
    private CaptureRequest.Builder reqBuilder;
    private ImageReader reader;
    private Surface previewSurface;

    private MediaCodec venc;
    private MediaCodec aenc;
    private AudioRecord record;
    private RtmpPublisher publisher;
    private Thread audioThread;
    private Thread drainThread;

    private int outW, outH, fps, bitrateKbps;
    private int rotation;         // 0/90/180/270
    private int sensorW, sensorH; // ImageReader 尺寸（横向，sensorW > sensorH）
    private int colorFmt = MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420SemiPlanar;
    private String url;
    private String audioMode;
    private int facing;
    private volatile boolean running;
    private boolean previewOnly;      // 纯预览（不编码、不推流）
    private boolean previewEnabled;   // 预览面是否挂在相机会话里（用户手动开关）
    private Range<Integer> fpsRangeCache;
    private String camId;
    private long firstVideoPts = -1;
    private long firstAudioPts = -1;
    private long ptsBase = -1;
    // 旋转时换编码器不断流：新编码器从 0 起算，靠 ptsOffset 接到时间轴上
    private volatile boolean vencActive;
    private long ptsOffset = 0;
    private long lastSentPts = -1;
    /** 会话重建代次：连续重建时只有最新一次生效，旧回调直接丢弃 */
    private int sessionGen;
    private int sessionRetry;
    private int feedCount, outCount;

    // 复用缓冲：每帧旋转目标
    private byte[] ySrc = new byte[0];
    private byte[] uSrc = new byte[0];
    private byte[] vSrc = new byte[0];
    private byte[] frameBuf = new byte[0];
    private int yLen, uLen, vLen;
    private int yRow, uRow, vRow, uPix, vPix;

    public CamPipeline(Context c, final Listener l) {
        this.ctx = c.getApplicationContext();
        // 回调一律投到主线程：相机与编码线程直接改界面会崩（CalledFromWrongThread）
        this.listener = (l == null) ? null : new Listener() {
            @Override public void onState(final String state, final String error) {
                main.post(new Runnable() { @Override public void run() { l.onState(state, error); } });
            }
            @Override public void onSize(final int w, final int h, final int f) {
                main.post(new Runnable() { @Override public void run() { l.onSize(w, h, f); } });
            }
            @Override public void onAudioState(final String text) {
                main.post(new Runnable() { @Override public void run() { l.onAudioState(text); } });
            }
            @Override public void onBitrate(final long bps) {
                main.post(new Runnable() { @Override public void run() { l.onBitrate(bps); } });
            }
            @Override public void onConnected() {
                main.post(new Runnable() { @Override public void run() { l.onConnected(); } });
            }
            @Override public void onRotation(final int degrees) {
                main.post(new Runnable() { @Override public void run() { l.onRotation(degrees); } });
            }
        };
    }

    public boolean isRunning() {
        return running;
    }

    public void start(final String url, final int res, final int bitrateKbps,
                      final int fps, final String audioModeStr, final int facing,
                      final Surface preview) {
        stop();
        this.url = url;
        this.bitrateKbps = bitrateKbps;
        this.fps = Math.max(1, fps);
        this.audioMode = audioModeStr == null ? "none" : audioModeStr;
        this.facing = facing;
        this.previewSurface = preview;
        this.previewOnly = false;
        this.previewEnabled = preview != null && preview.isValid();
        this.running = true;

        camThread = new HandlerThread("cam-yuv");
        camThread.start();
        camHandler = new Handler(camThread.getLooper());

        try {
            CameraManager cm = (CameraManager) ctx.getSystemService(Context.CAMERA_SERVICE);
            if (cm == null) {
                fail("取不到相机服务");
                return;
            }
            String id = pickCamera(cm, facing);
            if (id == null) {
                fail("没有可用相机");
                return;
            }
            camId = id;
            CameraCharacteristics ch = cm.getCameraCharacteristics(id);
            rotation = calcRotation(ch, facing);
            listener.onRotation(rotation);

            StreamConfigurationMap map = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
            if (map == null) {
                fail("相机不支持预览配置");
                return;
            }
            Size size = pickSize(map.getOutputSizes(ImageFormat.YUV_420_888), res);
            if (size == null) size = pickSize(map.getOutputSizes(ImageFormat.JPEG), res);
            if (size == null) {
                fail("找不到合适的采集分辨率");
                return;
            }
            // ImageReader 用 sensor 原生方向（横向）
            sensorW = Math.max(size.getWidth(), size.getHeight());
            sensorH = Math.min(size.getWidth(), size.getHeight());
            boolean swap = rotation == 90 || rotation == 270;
            outW = swap ? sensorH : sensorW;
            outH = swap ? sensorW : sensorH;
            outW &= ~1;
            outH &= ~1;

            android.util.Log.i(TAG, "geometry sensor=" + sensorW + "x" + sensorH
                    + " rot=" + rotation + " out=" + outW + "x" + outH + " res=" + res);
            listener.onSize(outW, outH, fps);
            listener.onState("准备中", "");

            publisher = new RtmpPublisher(new RtmpPublisher.Listener() {
                @Override public void onStarted(String u) { }
                @Override public void onConnected() {
                    main.post(new Runnable() {
                        @Override public void run() { listener.onConnected(); }
                    });
                }
                @Override public void onFailed(final String reason) {
                    android.util.Log.e(TAG, "publisher failed: " + reason);
                    main.post(new Runnable() {
                        @Override public void run() { listener.onState("连接失败", reason); }
                    });
                }
                @Override public void onDisconnected() {
                    main.post(new Runnable() {
                        @Override public void run() { listener.onState("连接断开", ""); }
                    });
                }
                @Override public void onBitrate(final long bps) {
                    main.post(new Runnable() {
                        @Override public void run() { listener.onBitrate(bps); }
                    });
                }
            });
            publisher.prepare(outW, outH, this.fps, 44100, false);

            startVideoEncoder();
            if (!"none".equals(audioMode)) startAudio();

            reader = ImageReader.newInstance(sensorW, sensorH, ImageFormat.YUV_420_888, 3);
            reader.setOnImageAvailableListener(onFrame, camHandler);

            openCamera(cm, id, ch);
            publisher.connect(url);
        } catch (Throwable t) {
            android.util.Log.e(TAG, "start error", t);
            fail("启动异常 " + t.getClass().getSimpleName() + ": " + t.getMessage());
        }
    }

    /**
     * 纯预览：真的打开相机并把预览面挂进会话，但不建编码器、不连 RTMP。
     * 用户点「打开画面」而当前没有推流时走这条路（相机指示灯会亮）。
     */
    public void startPreviewOnly(final int res, final int facing, final Surface preview) {
        stop();
        this.url = null;
        this.previewOnly = true;
        this.previewEnabled = preview != null && preview.isValid();
        this.previewSurface = preview;
        this.facing = facing;
        this.fps = 30;
        this.running = true;

        camThread = new HandlerThread("cam-preview");
        camThread.start();
        camHandler = new Handler(camThread.getLooper());

        try {
            CameraManager cm = (CameraManager) ctx.getSystemService(Context.CAMERA_SERVICE);
            if (cm == null) {
                fail("取不到相机服务");
                return;
            }
            String id = pickCamera(cm, facing);
            if (id == null) {
                fail("没有可用相机");
                return;
            }
            camId = id;
            CameraCharacteristics ch = cm.getCameraCharacteristics(id);
            rotation = calcRotation(ch, facing);
            listener.onRotation(rotation);

            StreamConfigurationMap map = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
            if (map == null) {
                fail("相机不支持预览配置");
                return;
            }
            Size size = pickSize(map.getOutputSizes(android.graphics.SurfaceTexture.class), res);
            if (size == null) size = pickSize(map.getOutputSizes(ImageFormat.YUV_420_888), res);
            if (size == null) {
                fail("找不到合适的预览分辨率");
                return;
            }
            sensorW = Math.max(size.getWidth(), size.getHeight());
            sensorH = Math.min(size.getWidth(), size.getHeight());
            boolean swap = rotation == 90 || rotation == 270;
            outW = (swap ? sensorH : sensorW) & ~1;
            outH = (swap ? sensorW : sensorH) & ~1;
            android.util.Log.i(TAG, "preview-only geometry sensor=" + sensorW + "x" + sensorH
                    + " rot=" + rotation);
            listener.onSize(outW, outH, fps);
            listener.onState("准备中", "");

            openCamera(cm, id, ch);
        } catch (Throwable t) {
            android.util.Log.e(TAG, "preview start error", t);
            fail("预览启动异常 " + t.getClass().getSimpleName() + ": " + t.getMessage());
        }
    }

    /** 预览面当前是否真的挂在会话里（Surface 失效时返回 false） */
    public boolean isPreviewEnabled() {
        return previewEnabled && previewSurface != null && previewSurface.isValid();
    }

    /** 推流中重挂预览面（界面重建后 SurfaceView 是新 Surface，得换掉旧的） */
    public void setPreviewSurface(Surface s) {
        this.previewSurface = s;
    }

    /**
     * 只重建相机会话（编码器与 RTMP 都不动）。
     * 旋转或 Surface 换新之后，旧会话里的输出面会失效、相机不再出帧，必须重建。
     */
    public void rebuildSession() {
        final Handler hh = camHandler;
        if (hh == null || !running) return;
        hh.post(new Runnable() {
            @Override public void run() {
                final int gen = ++sessionGen;
                try { if (session != null) session.close(); } catch (Throwable ignored) { }
                session = null;
                hh.postDelayed(new Runnable() {
                    @Override public void run() {
                        if (device != null && running && gen == sessionGen) createSession(fpsRangeCache);
                    }
                }, 120);
            }
        });
    }

    /**
     * 真实地增删预览输出面：重建相机会话，把 previewSurface 加进 / 移出 targets。
     * 编码器输入面不重建，所以推流不中断；预览通道是真的被创建/销毁，不是遮挡。
     */
    public void setPreviewEnabled(final boolean on) {
        this.previewEnabled = on;
        if (previewOnly) {
            if (!on) stop();   // 纯预览模式：关预览＝关相机
            return;
        }
        final Handler hh = camHandler;
        if (hh == null || device == null || reader == null) return;
        hh.post(new Runnable() {
            @Override public void run() {
                final int gen = ++sessionGen;
                try { if (session != null) session.close(); } catch (Throwable ignored) { }
                session = null;
                android.util.Log.i(TAG, "preview toggle " + on + " → rebuilding session");
                hh.postDelayed(new Runnable() {
                    @Override public void run() {
                        if (device != null && running && gen == sessionGen) createSession(fpsRangeCache);
                    }
                }, 80);
            }
        });
    }

    /**
     * 屏幕方向变了：只换视频编码器，RTMP 连接和相机会话都不动（预览不闪、不断流）。
     * 尺寸没变（只差 180°）时连编码器都不用换，只改像素旋转角。
     */
    public void switchGeometry(final int res, final int facing) {
        if (!running || previewOnly) return;
        final Handler hh = camHandler;
        final String id = camId;
        if (hh == null) return;
        hh.post(new Runnable() {
            @Override public void run() {
                try {
                    if (!running || venc == null) return;
                    CameraManager cm = (CameraManager) ctx.getSystemService(Context.CAMERA_SERVICE);
                    if (cm == null || id == null) return;
                    CameraCharacteristics ch = cm.getCameraCharacteristics(id);
                    int newRot = calcRotation(ch, facing);
                    boolean swap = newRot == 90 || newRot == 270;
                    int nw = (swap ? sensorH : sensorW) & ~1;
                    int nh = (swap ? sensorW : sensorH) & ~1;
                    int oldW = outW, oldH = outH;
                    rotation = newRot;
                    listener.onRotation(rotation);
                    if (nw == oldW && nh == oldH) {
                        android.util.Log.i(TAG, "geometry rotation-only rot=" + rotation + " " + outW + "x" + outH);
                        listener.onState("推流中", "");
                        return;
                    }
                    long step = 1000000L / Math.max(1, fps);

                    // 1) 停旧编码器输出线程
                    vencActive = false;
                    Thread old = drainThread;
                    drainThread = null;
                    if (old != null) {
                        try { old.join(500); } catch (InterruptedException ignored) { }
                    }
                    if (!running) return;   // 等旧 drain 线程期间 stop() 了：交给 stop() 收尾，别再起新编码器
                    // 2) 收旧编码器；新编码器从 0 起算，用 ptsOffset 接回原时间轴
                    try { if (venc != null) { venc.stop(); venc.release(); } } catch (Throwable ignored) { }
                    venc = null;
                    ptsOffset = Math.max(lastSentPts, ptsOffset) + step;
                    firstVideoPts = -1;
                    outW = nw;
                    outH = nh;
                    // 3) 新尺寸起编码器，相机会话保持原样
                    startVideoEncoder();
                    listener.onSize(outW, outH, fps);
                    listener.onState("推流中", "");
                    // 屏幕方向变了，SurfaceView 的 Surface 往往也跟着换；旧会话里有失效的输出面，
                    // 相机会停止出帧。这里重建会话（编码器与 RTMP 连接都不动，流不中断）。
                    android.util.Log.i(TAG, "geometry switched rot=" + rotation + " " + oldW + "x" + oldH
                            + " → " + outW + "x" + outH + " ptsOffset=" + ptsOffset);
                    try { if (session != null) session.close(); } catch (Throwable ignored) { }
                    session = null;
                    final int gen = ++sessionGen;
                    camHandler.postDelayed(new Runnable() {
                        @Override public void run() {
                            if (device != null && running && gen == sessionGen) createSession(fpsRangeCache);
                        }
                    }, 400);
                } catch (Throwable t) {
                    android.util.Log.e(TAG, "switchGeometry fail", t);
                    fail("旋转失败 " + t.getClass().getSimpleName() + ": " + t.getMessage());
                }
            }
        });
    }

    private int calcRotation(CameraCharacteristics ch, int facing) {
        Integer so = ch.get(CameraCharacteristics.SENSOR_ORIENTATION);
        int sensor = so == null ? 90 : so;
        int display = displayRotation();
        if (facing == 1) return (360 - sensor + display) % 360;
        return (sensor - display + 360) % 360;
    }

    private int displayRotation() {
        try {
            DisplayManager dm = (DisplayManager) ctx.getSystemService(Context.DISPLAY_SERVICE);
            Display d = dm == null ? null : dm.getDisplay(Display.DEFAULT_DISPLAY);
            int r = d == null ? 0 : d.getRotation();
            return (r & 3) * 90;
        } catch (Throwable t) {
            return 0;
        }
    }

    private String pickCamera(CameraManager cm, int facing) throws CameraAccessException {
        String fallback = null;
        for (String id : cm.getCameraIdList()) {
            if (fallback == null) fallback = id;
            CameraCharacteristics ch = cm.getCameraCharacteristics(id);
            Integer f = ch.get(CameraCharacteristics.LENS_FACING);
            if (f == null) continue;
            int want = facing == 1 ? CameraCharacteristics.LENS_FACING_FRONT
                    : CameraCharacteristics.LENS_FACING_BACK;
            if (f == want) return id;
        }
        return fallback;
    }

    private Size pickSize(Size[] sizes, int res) {
        if (sizes == null || sizes.length == 0) return null;
        int target = res >= 1080 ? 1920 : (res >= 720 ? 1280 : 640);
        Size best = null;
        for (Size s : sizes) {
            int w = Math.max(s.getWidth(), s.getHeight());
            int h = Math.min(s.getWidth(), s.getHeight());
            if (w * 9 != h * 16) continue;   // 只要 16:9
            if (w > target) continue;
            if (best == null || w > Math.max(best.getWidth(), best.getHeight())) {
                best = new Size(w, h);
            }
        }
        if (best != null) return best;
        Size s = sizes[0];
        return new Size(Math.max(s.getWidth(), s.getHeight()), Math.min(s.getWidth(), s.getHeight()));
    }

    // ---------- 视频编码（ByteBuffer 输入） ----------

    private void startVideoEncoder() throws Exception {
        MediaFormat f = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, outW, outH);
        f.setInteger(MediaFormat.KEY_COLOR_FORMAT, colorFmt);
        f.setInteger(MediaFormat.KEY_BIT_RATE, bitrateKbps * 1024);
        f.setInteger(MediaFormat.KEY_FRAME_RATE, fps);
        f.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, Math.max(1, Status.gop));
        try {
            venc = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
            venc.configure(f, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        } catch (Throwable first) {
            android.util.Log.w(TAG, "semipalanar rejected, try planar", first);
            try { if (venc != null) venc.release(); } catch (Throwable ignored) { }
            colorFmt = MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Planar;
            f.setInteger(MediaFormat.KEY_COLOR_FORMAT, colorFmt);
            venc = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
            venc.configure(f, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        }
        venc.start();
        android.util.Log.i(TAG, "venc started colorFmt=" + colorFmt + " " + outW + "x" + outH);

        vencActive = true;
        drainThread = new Thread(new Runnable() {
            @Override public void run() { drainVideo(); }
        }, "cam-vdrain");
        drainThread.start();
    }

    private void drainVideo() {
        final MediaCodec v = venc;     // 本次线程只服务这一个编码器
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        boolean formatSent = false;
        while (running && vencActive) {
            try {
                int idx = v.dequeueOutputBuffer(info, 10000);
                if (idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    MediaFormat of = v.getOutputFormat();
                    byte[] csd0 = getBytes(of, "csd-0");
                    byte[] csd1 = getBytes(of, "csd-1");
                    byte[][] sp = splitSpsPps(csd0, csd1);
                    if (sp != null) {
                        publisher.onVideoFormat(sp[0], sp[1], outW, outH);
                        formatSent = true;
                    }
                    continue;
                }
                if (idx < 0) continue;
                ByteBuffer ob = v.getOutputBuffer(idx);
                if (ob != null && info.size > 0) {
                    ob.position(info.offset);
                    ob.limit(info.offset + info.size);
                    byte[] payload = new byte[info.size];
                    ob.get(payload);
                    if (firstVideoPts < 0) firstVideoPts = info.presentationTimeUs;
                    boolean key = (info.flags & MediaCodec.BUFFER_FLAG_KEY_FRAME) != 0;
                    byte[] frame = toAnnexB(payload);
                    if (!formatSent && key && frame.length > 5 && (frame[4] & 0x1f) == 7) {
                        // 等不到 onOutputFormatChanged 时，用首个关键帧里的 SPS/PPS 兜底
                        byte[][] sp = splitSpsPps(payload, null);
                        if (sp != null) {
                            publisher.onVideoFormat(sp[0], sp[1], outW, outH);
                            formatSent = true;
                        }
                    }
                    long pts = info.presentationTimeUs - firstVideoPts + ptsOffset;
                    if (pts > lastSentPts) lastSentPts = pts;
                    publisher.sendVideo(frame, pts, key);
                    if (++outCount == 1) {
                        android.util.Log.i(TAG, "first video packet " + outW + "x" + outH
                                + " size=" + info.size + " key=" + key);
                    }
                }
                v.releaseOutputBuffer(idx, false);
            } catch (Throwable t) {
                if (running && vencActive) android.util.Log.e(TAG, "video drain error", t);
                break;
            }
        }
    }

    // ---------- 相机帧 → 旋转 → 送编码器 ----------

    private final ImageReader.OnImageAvailableListener onFrame = new ImageReader.OnImageAvailableListener() {
        @Override public void onImageAvailable(ImageReader r) {
            Image img = null;
            try {
                img = r.acquireLatestImage();
                if (img == null) return;
                feed(img);
            } catch (Throwable t) {
                android.util.Log.e(TAG, "frame error", t);
            } finally {
                if (img != null) {
                    try { img.close(); } catch (Throwable ignored) { }
                }
            }
        }
    };

    private void feed(Image img) {
        if (!running || venc == null) return;
        fillFrame(img);

        int need = outW * outH * 3 / 2;
        int idx;
        try {
            idx = venc.dequeueInputBuffer(0);
        } catch (Throwable t) {
            return;
        }
        if (idx < 0) return;   // 编码器忙，丢这一帧
        try {
            ByteBuffer ib = venc.getInputBuffer(idx);
            if (ib == null) {
                venc.queueInputBuffer(idx, 0, 0, 0, 0);
                return;
            }
            if (ptsBase < 0) ptsBase = System.nanoTime() / 1000L;
            long pts = System.nanoTime() / 1000L - ptsBase;
            ib.clear();
            ib.put(frameBuf, 0, Math.min(need, frameBuf.length));
            venc.queueInputBuffer(idx, 0, need, pts, 0);
            if (++feedCount == 1) {
                android.util.Log.i(TAG, "first frame fed src=" + sensorW + "x" + sensorH
                        + " out=" + outW + "x" + outH + " rot=" + rotation);
            }
        } catch (Throwable t) {
            android.util.Log.e(TAG, "queue frame error", t);
        }
    }

    /** YUV_420_888 → 旋转 → NV12/I420 填入 frameBuf */
    private void fillFrame(Image img) {
        Image.Plane[] ps = img.getPlanes();
        Image.Plane p0 = ps[0], p1 = ps[1], p2 = ps[2];
        if (ySrc.length < p0.getRowStride() * sensorH) {
            ySrc = new byte[p0.getRowStride() * sensorH];
        }
        ByteBuffer b0 = p0.getBuffer();
        yLen = Math.min(ySrc.length, b0.remaining());
        b0.get(ySrc, 0, yLen);
        yRow = p0.getRowStride();

        if (uSrc.length < p1.getRowStride() * (sensorH / 2 + 1)) {
            uSrc = new byte[p1.getRowStride() * (sensorH / 2 + 1)];
        }
        ByteBuffer b1 = p1.getBuffer();
        uLen = Math.min(uSrc.length, b1.remaining());
        b1.get(uSrc, 0, uLen);
        uRow = p1.getRowStride();
        uPix = p1.getPixelStride();

        if (vSrc.length < p2.getRowStride() * (sensorH / 2 + 1)) {
            vSrc = new byte[p2.getRowStride() * (sensorH / 2 + 1)];
        }
        ByteBuffer b2 = p2.getBuffer();
        vLen = Math.min(vSrc.length, b2.remaining());
        b2.get(vSrc, 0, vLen);
        vRow = p2.getRowStride();
        vPix = p2.getPixelStride();

        int need = outW * outH * 3 / 2;
        if (frameBuf.length < need) frameBuf = new byte[need];

        rotateY(frameBuf);
        rotateUV(frameBuf);
    }

    /** Y 平面：源 sensorW×sensorH（行距 yRow）→ 目标 outW×outH */
    private void rotateY(byte[] dst) {
        final int sw = sensorW, sh = sensorH, dw = outW, dh = outH;
        final byte[] src = ySrc;
        final int stride = yRow;
        final int rot = rotation;
        if (rot == 0) {
            for (int y = 0; y < sh && y < dh; y++) {
                int from = y * stride;
                if (from + dw > yLen) break;
                System.arraycopy(src, from, dst, y * dw, dw);
            }
            return;
        }
        // 分块，缓解旋转写入的缓存不友好
        final int T = 16;
        for (int by = 0; by < sh; by += T) {
            int ymax = Math.min(by + T, sh);
            for (int bx = 0; bx < sw; bx += T) {
                int xmax = Math.min(bx + T, sw);
                for (int y = by; y < ymax; y++) {
                    int base = y * stride;
                    if (base + xmax > yLen) break;
                    for (int x = bx; x < xmax; x++) {
                        byte v = src[base + x];
                        switch (rot) {
                            case 90:  dst[x * dw + (sh - 1 - y)] = v; break;
                            case 180: dst[(sh - 1 - y) * dw + (sw - 1 - x)] = v; break;
                            case 270: dst[(sw - 1 - x) * dw + y] = v; break;
                            default:  dst[y * dw + x] = v; break;
                        }
                    }
                }
            }
        }
    }

    /** UV 平面：把 (sensorW/2, sensorH/2) 的两通道图按同角度旋转 */
    private void rotateUV(byte[] dst) {
        final int sw = sensorW / 2, sh = sensorH / 2;
        final int dw = outW / 2, dh = outH / 2;
        final int ySize = outW * outH;
        final int rot = rotation;
        final boolean semi = colorFmt == MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420SemiPlanar;
        final int uBase = ySize;
        final int vBase = semi ? ySize : ySize + dw * dh;
        final int T = 16;
        for (int by = 0; by < sh; by += T) {
            int ymax = Math.min(by + T, sh);
            for (int bx = 0; bx < sw; bx += T) {
                int xmax = Math.min(bx + T, sw);
                for (int y = by; y < ymax; y++) {
                    for (int x = bx; x < xmax; x++) {
                        int ui = y * uRow + x * uPix;
                        int vi = y * vRow + x * vPix;
                        if (ui >= uLen || vi >= vLen) continue;
                        byte u = uSrc[ui], v = vSrc[vi];
                        int dx, dy;
                        switch (rot) {
                            case 90:  dx = sh - 1 - y; dy = x; break;
                            case 180: dx = sw - 1 - x; dy = sh - 1 - y; break;
                            case 270: dx = y; dy = sw - 1 - x; break;
                            default:  dx = x; dy = y; break;
                        }
                        if (dx < 0 || dx >= dw || dy < 0 || dy >= dh) continue;
                        int di = dy * dw + dx;
                        if (semi) {
                            dst[uBase + di * 2] = u;
                            dst[uBase + di * 2 + 1] = v;
                        } else {
                            dst[uBase + di] = u;
                            dst[vBase + di] = v;
                        }
                    }
                }
            }
        }
    }

    // ---------- 音频 ----------

    private void startAudio() {
        try {
            int sample = 44100;
            int minBuf = AudioRecord.getMinBufferSize(sample,
                    AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
            int bufSize = Math.max(minBuf * 2, 8192);
            record = new AudioRecord(MediaRecorder.AudioSource.CAMCORDER, sample,
                    AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, bufSize);
            record.startRecording();

            MediaFormat af = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, sample, 1);
            af.setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC);
            af.setInteger(MediaFormat.KEY_BIT_RATE, 96000);
            af.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384);
            aenc = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC);
            aenc.configure(af, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
            aenc.start();
            listener.onAudioState("麦克风(已启动)");

            audioThread = new Thread(new Runnable() {
                @Override public void run() { pumpAudio(); }
            }, "cam-audio");
            audioThread.start();
        } catch (Throwable t) {
            android.util.Log.e(TAG, "audio start fail", t);
            listener.onAudioState("麦克风启动失败");
            // 清理已经创建出来的 AudioRecord / MediaCodec / 线程，别让半成品占着麦克风
            try { if (aenc != null) aenc.stop(); } catch (Throwable ignored) { }
            try { if (aenc != null) aenc.release(); } catch (Throwable ignored) { }
            aenc = null;
            try { if (record != null) record.stop(); } catch (Throwable ignored) { }
            try { if (record != null) record.release(); } catch (Throwable ignored) { }
            record = null;
            final Thread at = audioThread;
            audioThread = null;
            if (at != null && at != Thread.currentThread()) {
                try { at.join(200); } catch (InterruptedException ignored) { }
            }
        }
    }

    private void pumpAudio() {
        final AudioRecord rec = record;
        final MediaCodec enc = aenc;
        if (rec == null || enc == null) return;
        byte[] pcm = new byte[4096];
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        while (running) {
            try {
                int n = rec.read(pcm, 0, pcm.length);
                if (n <= 0) continue;
                int idx = enc.dequeueInputBuffer(10000);
                if (idx >= 0) {
                    ByteBuffer ib = enc.getInputBuffer(idx);
                    if (ib != null) {
                        ib.clear();
                        ib.put(pcm, 0, n);
                        if (ptsBase < 0) ptsBase = System.nanoTime() / 1000L;
                        long pts = System.nanoTime() / 1000L - ptsBase;
                        enc.queueInputBuffer(idx, 0, n, pts, 0);
                    } else {
                        enc.queueInputBuffer(idx, 0, 0, 0, 0);
                    }
                }
                int oi = enc.dequeueOutputBuffer(info, 0);
                while (oi >= 0) {
                    ByteBuffer ob = enc.getOutputBuffer(oi);
                    if (ob != null && info.size > 0
                            && (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) == 0) {
                        ob.position(info.offset);
                        ob.limit(info.offset + info.size);
                        byte[] frame = new byte[info.size];
                        ob.get(frame);
                        if (firstAudioPts < 0) firstAudioPts = info.presentationTimeUs;
                        publisher.sendAudio(frame, info.presentationTimeUs - firstAudioPts);
                    }
                    enc.releaseOutputBuffer(oi, false);
                    oi = enc.dequeueOutputBuffer(info, 0);
                }
            } catch (Throwable t) {
                if (running) android.util.Log.e(TAG, "audio pump error", t);
                break;
            }
        }
    }

    // ---------- 相机打开 ----------

    private void openCamera(CameraManager cm, final String id, CameraCharacteristics ch)
            throws CameraAccessException {
        Range<Integer>[] ranges = ch.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES);
        final Range<Integer> fpsRange;
        if (ranges != null && ranges.length > 0) {
            Range<Integer> best = ranges[0];
            for (Range<Integer> r : ranges) {
                if (r.getUpper() >= fps && r.getLower() <= fps) {
                    if (r.getUpper() - r.getLower() < best.getUpper() - best.getLower()) best = r;
                }
            }
            fpsRange = best;
        } else {
            fpsRange = null;
        }

        cm.openCamera(id, new CameraDevice.StateCallback() {
            @Override public void onOpened(CameraDevice d) {
                if (!running) {   // stop 已发生：别把相机重新接回来
                    try { d.close(); } catch (Throwable ignored) { }
                    return;
                }
                device = d;
                android.util.Log.i(TAG, "camera opened " + id);
                createSession(fpsRange);
            }
            @Override public void onDisconnected(CameraDevice d) {
                try { d.close(); } catch (Throwable ignored) { }
                if (device == d) device = null;
                if (running) fail("相机被占用");
            }
            @Override public void onError(CameraDevice d, int code) {
                try { d.close(); } catch (Throwable ignored) { }
                if (device == d) device = null;
                if (running) fail("相机打开失败 code=" + code);
            }
        }, camHandler);
    }

    private void createSession(final Range<Integer> fpsRange) {
        if (!running) return;   // 已 stop：别在已关闭的相机上建会话
        this.fpsRangeCache = fpsRange;
        final int gen = sessionGen;
        try {
            List<Surface> targets = new ArrayList<>();
            final Surface readerSurface = reader == null ? null : reader.getSurface();
            if (readerSurface != null) targets.add(readerSurface);
            final boolean hasPreview = previewSurface != null && previewSurface.isValid()
                    && (previewOnly || previewEnabled);
            if (hasPreview) targets.add(previewSurface);
            if (targets.isEmpty()) {
                fail("没有可用的相机会话输出面");
                return;
            }

            device.createCaptureSession(targets, new CameraCaptureSession.StateCallback() {
                @Override public void onConfigured(CameraCaptureSession s) {
                    if (gen != sessionGen) {
                        try { s.close(); } catch (Throwable ignored) { }
                        return;
                    }
                    session = s;
                    try {
                        reqBuilder = device.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                        if (readerSurface != null) reqBuilder.addTarget(readerSurface);
                        if (hasPreview) reqBuilder.addTarget(previewSurface);
                        reqBuilder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO);
                        if (fpsRange != null) {
                            reqBuilder.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, fpsRange);
                        }
                        session.setRepeatingRequest(reqBuilder.build(), null, camHandler);
                        sessionRetry = 0;
                        android.util.Log.i(TAG, "session configured preview=" + hasPreview
                                + " previewOnly=" + previewOnly);
                        listener.onState(previewOnly ? "预览中" : "推流中", "");
                    } catch (Throwable t) {
                        fail("请求相机帧失败 " + t.getClass().getSimpleName() + ": " + t.getMessage());
                    }
                }
                @Override public void onConfigureFailed(CameraCaptureSession s) {
                    try { s.close(); } catch (Throwable ignored) { }
                    if (gen != sessionGen) return;
                    // 旋转时会连续重建会话，旧请求失败属正常抖动：重试两次，别整条流报错停掉
                    if (sessionRetry < 2) {
                        sessionRetry++;
                        android.util.Log.w(TAG, "session configure failed, retry " + sessionRetry);
                        camHandler.postDelayed(new Runnable() {
                            @Override public void run() {
                                if (device != null && running && gen == sessionGen) createSession(fpsRange);
                            }
                        }, 300);
                        return;
                    }
                    if (previewOnly) fail("相机会话配置失败（预览分辨率可能不支持）");
                    else if (hasPreview) fail("相机会话配置失败（该分辨率可能不支持双输出）");
                    else fail("相机会话配置失败");
                }
            }, camHandler);
        } catch (Throwable t) {
            fail("建会话失败 " + t.getClass().getSimpleName() + ": " + t.getMessage());
        }
    }

    private void fail(String msg) {
        android.util.Log.e(TAG, msg);
        listener.onState("启动异常", msg);
        stop();
    }

    public void stop() {
        running = false;
        vencActive = false;
        sessionGen++;
        previewOnly = false;
        previewEnabled = false;

        // 1) 先让相机回调线程（帧回调/会话回调都在它上面）停止收活
        final Thread self = Thread.currentThread();
        final HandlerThread ct = camThread;
        camThread = null;
        camHandler = null;
        if (ct != null) {
            try { ct.quitSafely(); } catch (Throwable ignored) { }
        }

        // 2) 通知编码/音频线程退出，并在有限时间内等它们离开（不在 camThread 自身上 join 自己）
        final Thread dt = drainThread;
        drainThread = null;
        final Thread at = audioThread;
        audioThread = null;
        // 音频线程可能正阻塞在 record.read()：先 stop 录音打断它（release 留到线程退出后）
        try {
            if (record != null && record.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) record.stop();
        } catch (Throwable ignored) { }
        final long deadline = System.currentTimeMillis() + 350L;
        joinBounded(dt, self, deadline);
        joinBounded(at, self, deadline);
        joinBounded(ct, self, deadline);

        // 3) 线程已尽力停下（或 stop 就发生在 camThread 上），再释放 codec/相机/RTMP；
        //    字段先置空，万一有漏网的晚到回调也只会看到 null 而直接跳过
        final CameraCaptureSession ss = session;
        session = null;
        try { if (ss != null) ss.close(); } catch (Throwable ignored) { }
        final CameraDevice dev = device;
        device = null;
        try { if (dev != null) dev.close(); } catch (Throwable ignored) { }
        final ImageReader rd = reader;
        reader = null;
        try { if (rd != null) rd.close(); } catch (Throwable ignored) { }
        final AudioRecord rec = record;
        record = null;
        try { if (rec != null) rec.stop(); } catch (Throwable ignored) { }
        try { if (rec != null) rec.release(); } catch (Throwable ignored) { }
        final MediaCodec a = aenc;
        aenc = null;
        try { if (a != null) a.stop(); } catch (Throwable ignored) { }
        try { if (a != null) a.release(); } catch (Throwable ignored) { }
        final MediaCodec v = venc;
        venc = null;
        try { if (v != null) v.stop(); } catch (Throwable ignored) { }
        try { if (v != null) v.release(); } catch (Throwable ignored) { }
        final RtmpPublisher pub = publisher;
        publisher = null;
        try { if (pub != null) pub.disconnect(); } catch (Throwable ignored) { }
        listener.onState("已停止", "");
    }

    /** 有限等待线程退出：跳过自己（在 camThread 上调用 stop 时不能 join 自己），总预算由 deadline 控制 */
    private static void joinBounded(Thread t, Thread self, long deadline) {
        if (t == null || t == self) return;
        long left = deadline - System.currentTimeMillis();
        if (left <= 0) return;
        try { t.join(Math.min(left, 150L)); } catch (InterruptedException ignored) { }
    }

    // ---------- H264 工具（与 H264Encoder 同一套：解码端按 AnnexB 解析） ----------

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

    private static byte[][] splitSpsPps(byte[] csd0, byte[] csd1) {
        try {
            List<byte[]> nals = new ArrayList<>();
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
            return new byte[][]{withStartCode(sps), withStartCode(pps)};
        } catch (Throwable t) {
            return null;
        }
    }

    private static List<byte[]> splitAnnexB(byte[] data) {
        List<byte[]> out = new ArrayList<>();
        int i = 0, n = data.length, start = -1;
        while (i + 2 < n) {
            if (data[i] == 0 && data[i + 1] == 0 && data[i + 2] == 1) {
                if (start >= 0) {
                    int end = i;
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

    private static byte[] toAnnexB(byte[] payload) {
        int n = payload.length;
        if (n >= 4 && payload[0] == 0 && payload[1] == 0 && payload[2] == 0 && payload[3] == 1) return payload;
        if (n >= 3 && payload[0] == 0 && payload[1] == 0 && payload[2] == 1) return payload;
        List<byte[]> nals = new ArrayList<>();
        int i = 0, guard = 0;
        while (i + 4 <= n) {
            int len = ((payload[i] & 0xff) << 24) | ((payload[i + 1] & 0xff) << 16)
                    | ((payload[i + 2] & 0xff) << 8) | (payload[i + 3] & 0xff);
            if (len <= 0 || i + 4 + len > n) return payload;
            nals.add(java.util.Arrays.copyOfRange(payload, i + 4, i + 4 + len));
            i += 4 + len;
            if (++guard > 256) return payload;
        }
        if (nals.isEmpty()) return payload;
        byte[] out = new byte[n + nals.size() * 4];
        int p = 0;
        for (byte[] nal : nals) {
            out[p++] = 0; out[p++] = 0; out[p++] = 0; out[p++] = 1;
            System.arraycopy(nal, 0, out, p, nal.length);
            p += nal.length;
        }
        return java.util.Arrays.copyOf(out, p);
    }
}
