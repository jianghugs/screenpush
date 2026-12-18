package com.dsh.screenpush;

/** 进程内状态，界面轮询显示 */
public class Status {
    public static volatile String state = "空闲";
    public static volatile long bitrateKbps = 0;
    public static volatile long startMs = 0;
    public static volatile int retry = 0;
    public static volatile boolean running = false;
    public static volatile String lastError = "";
    public static volatile String target = "";
    public static volatile String size = "";
    /** P2 自适应码率：是否启用、当前目标 kbps */
    public static volatile boolean adaptive = false;
    public static volatile int adaptKbps = 0;
    public static volatile String audioText = "-";
    /** 视频源：0 屏幕 / 1 后置 / 2 前置 */
    public static volatile int source = 0;
    /** 设备序列号（同 adb devices） */
    public static volatile String serial = "";
    /** H.264 关键帧间隔（秒）：服务端 cfg.gop 下发，默认 2（与 server 默认一致） */
    public static volatile int gop = 2;
    /** 断流自动重连：服务端 cfg.reconnect 下发，默认开 */
    public static volatile boolean reconnect = true;

    /** 录屏授权 token 缓存（进程内复用，避免每次都弹系统确认框） */
    public static volatile int projRc = 0;
    public static volatile android.content.Intent projData = null;

    public static void reset() {
        state = "空闲"; bitrateKbps = 0; startMs = 0; retry = 0;
        running = false; lastError = ""; target = ""; size = ""; audioText = "-";
        adaptive = false; adaptKbps = 0;
    }
}
