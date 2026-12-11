package com.dsh.screenpush;

import android.content.Context;
import android.graphics.drawable.GradientDrawable;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.TextView;

/** 统一的配色 / 尺寸 / 小控件工厂 */
public class Ui {
    public static final int BG = 0xFF12141A;
    public static final int CARD = 0xFF1B1E26;
    public static final int FIELD = 0xFF232733;
    public static final int LINE = 0xFF2B3040;
    public static final int TXT = 0xFFE8EAF0;
    public static final int SUB = 0xFF868DA3;
    public static final int DIM = 0xFF5E6579;
    public static final int GREEN = 0xFF3DDC97;
    public static final int RED = 0xFFFF5A5A;

    public static int dp(Context c, float v) {
        return Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v,
                c.getResources().getDisplayMetrics()));
    }

    public static GradientDrawable round(int color, float radius) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(color);
        g.setCornerRadius(radius);
        return g;
    }

    public static GradientDrawable round(int color, float radius, int strokeColor, float strokeW) {
        GradientDrawable g = round(color, radius);
        g.setStroke(Math.max(1, Math.round(strokeW)), strokeColor);
        return g;
    }

    public static GradientDrawable circle(int color) {
        GradientDrawable g = new GradientDrawable();
        g.setShape(GradientDrawable.OVAL);
        g.setColor(color);
        return g;
    }

    public static TextView tv(Context c, String s, float sp, int color) {
        TextView t = new TextView(c);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(color);
        return t;
    }

    public static LinearLayout row(Context c) {
        LinearLayout l = new LinearLayout(c);
        l.setOrientation(LinearLayout.HORIZONTAL);
        l.setGravity(Gravity.CENTER_VERTICAL);
        return l;
    }

    public static LinearLayout col(Context c) {
        LinearLayout l = new LinearLayout(c);
        l.setOrientation(LinearLayout.VERTICAL);
        return l;
    }

    /** 分段选择控件 */
    public static class Seg extends LinearLayout {
        public interface OnPick { void onPick(int index); }

        private final TextView[] items;
        private int index;
        private OnPick pick;
        private boolean[] dis;

        public Seg(Context c, String[] labels, int selected, OnPick p) {
            super(c);
            setOrientation(HORIZONTAL);
            setBackground(round(FIELD, dp(c, 11)));
            int pad = dp(c, 3);
            setPadding(pad, pad, pad, pad);
            items = new TextView[labels.length];
            index = Math.max(0, Math.min(selected, labels.length - 1));
            this.pick = p;
            for (int i = 0; i < labels.length; i++) {
                final int idx = i;
                TextView t = tv(c, labels[i], 12f, SUB);
                t.setGravity(Gravity.CENTER);
                int pv = dp(c, 8), ph = dp(c, 4);
                t.setPadding(ph, pv, ph, pv);
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0,
                        LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
                lp.setMargins(dp(c, 1.5f), 0, dp(c, 1.5f), 0);
                t.setLayoutParams(lp);
                t.setOnClickListener(new OnClickListener() {
                    @Override public void onClick(View v) { setIndex(idx, true); }
                });
                items[i] = t;
                addView(t);
            }
            paint();
        }

        public int getIndex() { return index; }

        public void setDisabled(boolean[] d) {
            dis = d;
            paint();
        }

        public boolean isDisabled(int i) {
            return dis != null && i >= 0 && i < dis.length && dis[i];
        }

        public void setIndex(int i, boolean notify) {
            int j = Math.max(0, Math.min(i, items.length - 1));
            if (isDisabled(j) && j != index) return;   // 置灰档点不动
            index = j;
            paint();
            if (notify && pick != null) pick.onPick(index);
        }

        private void paint() {
            Context c = getContext();
            for (int i = 0; i < items.length; i++) {
                if (isDisabled(i)) {
                    items[i].setTextColor(0xFF3B4147);
                    items[i].setTypeface(null, android.graphics.Typeface.NORMAL);
                    items[i].setBackground(null);
                    continue;
                }
                boolean on = i == index;
                items[i].setTextColor(on ? 0xFF0B1410 : SUB);
                items[i].setTypeface(null, on ? android.graphics.Typeface.BOLD
                        : android.graphics.Typeface.NORMAL);
                items[i].setBackground(on ? Ui.round(GREEN, dp(c, 9)) : null);
            }
        }
    }
}
