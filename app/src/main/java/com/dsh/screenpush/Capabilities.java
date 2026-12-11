package com.dsh.screenpush;

import android.media.MediaCodecInfo;
import android.media.MediaCodecList;
import android.util.Range;

/**
 * H.264 编码能力探测。
 *
 * 界面上的分辨率/帧率档位能不能选，由这里说了算 —— 别写死。
 * 手机屏短边只有 1080 时，1440 档就该置灰；1080p60 不是每台机器都有，也要问过编码器。
 */
public class Capabilities {

    private static boolean probed;
    private static boolean hasAvc;
    private static int maxW, maxH;

    private static synchronized void probe() {
        if (probed) return;
        probed = true;
        try {
            MediaCodecList list = new MediaCodecList(MediaCodecList.REGULAR_CODECS);
            for (MediaCodecInfo info : list.getCodecInfos()) {
                if (!info.isEncoder()) continue;
                for (String type : info.getSupportedTypes()) {
                    if (!"video/avc".equalsIgnoreCase(type)) continue;
                    MediaCodecInfo.CodecCapabilities caps = info.getCapabilitiesForType(type);
                    if (caps == null || caps.getVideoCapabilities() == null) continue;
                    MediaCodecInfo.VideoCapabilities v = caps.getVideoCapabilities();
                    Range<Integer> wr = v.getSupportedWidths();
                    Range<Integer> hr = v.getSupportedHeights();
                    if (wr != null) maxW = Math.max(maxW, wr.getUpper());
                    if (hr != null) maxH = Math.max(maxH, hr.getUpper());
                    hasAvc = true;
                }
            }
        } catch (Throwable ignored) {
            // 探测失败就当不支持，界面会退回默认档
        }
    }

    public static boolean hasAvc() {
        probe();
        return hasAvc;
    }

    /** 有没有哪个 H.264 编码器能吃下这个尺寸 + 帧率 */
    public static boolean supports(int w, int h, int fps) {
        probe();
        if (!hasAvc) return false;
        try {
            MediaCodecList list = new MediaCodecList(MediaCodecList.REGULAR_CODECS);
            for (MediaCodecInfo info : list.getCodecInfos()) {
                if (!info.isEncoder()) continue;
                for (String type : info.getSupportedTypes()) {
                    if (!"video/avc".equalsIgnoreCase(type)) continue;
                    MediaCodecInfo.CodecCapabilities caps = info.getCapabilitiesForType(type);
                    if (caps == null || caps.getVideoCapabilities() == null) continue;
                    MediaCodecInfo.VideoCapabilities v = caps.getVideoCapabilities();
                    if (!v.isSizeSupported(w, h)) continue;
                    Range<Double> fr = v.getSupportedFrameRatesFor(w, h);
                    if (fr == null || fr.contains((double) fps)) return true;
                }
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    /**
     * 尺寸是否落在编码器声明的高宽范围内。
     * 不用 isSizeSupported：不少设备对 1080x2400 这类竖屏非标尺寸会误报 false，
     * 但实际 configure 是能跑的。
     */
    public static boolean supportsSize(int w, int h) {
        probe();
        if (!hasAvc) return false;
        try {
            MediaCodecList list = new MediaCodecList(MediaCodecList.REGULAR_CODECS);
            for (MediaCodecInfo info : list.getCodecInfos()) {
                if (!info.isEncoder()) continue;
                for (String type : info.getSupportedTypes()) {
                    if (!"video/avc".equalsIgnoreCase(type)) continue;
                    MediaCodecInfo.CodecCapabilities caps = info.getCapabilitiesForType(type);
                    if (caps == null || caps.getVideoCapabilities() == null) continue;
                    MediaCodecInfo.VideoCapabilities v = caps.getVideoCapabilities();
                    Range<Integer> wr = v.getSupportedWidths();
                    Range<Integer> hr = v.getSupportedHeights();
                    boolean okW = wr != null && (wr.contains(w) || wr.contains(h));
                    boolean okH = hr != null && (hr.contains(h) || hr.contains(w));
                    if (okW && okH) return true;
                    // 范围判断不过时再用 isSizeSupported 两个方向兜底（部分机型只认其中一种）
                    try {
                        if (v.isSizeSupported(Math.min(w, h), Math.max(w, h))) return true;
                    } catch (Throwable ignored2) { }
                    try {
                        if (v.isSizeSupported(Math.max(w, h), Math.min(w, h))) return true;
                    } catch (Throwable ignored3) { }
                }
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    /** 该尺寸下能到的最高帧率；探测不到就按 30 兜底（不要因为查不到就把档位全灰掉） */
    public static int maxFps(int w, int h) {
        probe();
        if (!hasAvc) return 30;
        int best = 0;
        try {
            MediaCodecList list = new MediaCodecList(MediaCodecList.REGULAR_CODECS);
            for (MediaCodecInfo info : list.getCodecInfos()) {
                if (!info.isEncoder()) continue;
                for (String type : info.getSupportedTypes()) {
                    if (!"video/avc".equalsIgnoreCase(type)) continue;
                    MediaCodecInfo.CodecCapabilities caps = info.getCapabilitiesForType(type);
                    if (caps == null || caps.getVideoCapabilities() == null) continue;
                    MediaCodecInfo.VideoCapabilities v = caps.getVideoCapabilities();
                    int up = 0;
                    try {
                        Range<Double> fr = v.getSupportedFrameRatesFor(w, h);
                        if (fr != null && fr.getUpper() != null) up = fr.getUpper().intValue();
                    } catch (Throwable ignored2) {
                        up = 0;
                    }
                    if (up == 0) {
                        Range<Integer> gi = v.getSupportedFrameRates();
                        if (gi != null && gi.getUpper() != null) up = gi.getUpper();
                    }
                    if (up > 0) best = Math.max(best, up);
                }
            }
        } catch (Throwable ignored) {
        }
        return best > 0 ? best : 30;
    }

    public static String summary() {
        probe();
        if (!hasAvc) return "未找到 H.264 编码器";
        return "H.264 编码器能力上限 " + maxW + "×" + maxH;
    }
}
