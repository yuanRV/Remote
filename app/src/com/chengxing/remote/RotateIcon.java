package com.chengxing.remote;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.view.View;
import android.view.animation.LinearInterpolator;

import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * 转屏按钮：主人给的那张圆环箭头图。
 *
 * 一共转两圈，但拆成两段：先转一圈，然后翻屏，翻完接着转第二圈。
 * 之所以拆开，是因为翻屏那一下系统在重排界面，这段时间里转多少都看不见。
 */
public class RotateIcon extends View {

    /** 每半段（一圈）用的时间 */
    public static final int HALF_MS = 500;

    private static final List<RotateIcon> LIVE = new ArrayList<>();
    private static ValueAnimator sAnim;
    private static float sAngle = 0f;
    private static boolean sResumePending = false;

    private Bitmap bm;
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final RectF dst = new RectF();

    public RotateIcon(Context c) {
        super(c);
        try {
            InputStream is = c.getAssets().open("rotate_icon.png");
            bm = BitmapFactory.decodeStream(is);
            is.close();
        } catch (Exception e) {
            bm = null;
        }
    }

    /** 翻屏前那一圈 */
    public void spinFirstHalf() {
        animate(0f, 360f);
    }

    /** 翻屏后那一圈 */
    public void spinSecondHalf() {
        animate(360f, 720f);
    }

    /** 翻屏已经开始，等界面稳住了再转第二圈 */
    public static void markResumePending() {
        sResumePending = true;
    }

    public static boolean consumeResumePending() {
        boolean b = sResumePending;
        sResumePending = false;
        return b;
    }

    private void animate(float from, float to) {
        if (sAnim != null) sAnim.cancel();
        sAngle = from;
        sAnim = ValueAnimator.ofFloat(from, to);
        sAnim.setDuration(HALF_MS);
        sAnim.setInterpolator(new LinearInterpolator());
        sAnim.addUpdateListener(new ValueAnimator.AnimatorUpdateListener() {
            @Override
            public void onAnimationUpdate(ValueAnimator a) {
                sAngle = (Float) a.getAnimatedValue();
                for (int i = 0; i < LIVE.size(); i++) {
                    LIVE.get(i).invalidate();
                }
            }
        });
        sAnim.start();
    }

    @Override
    protected void onAttachedToWindow() {
        super.onAttachedToWindow();
        if (!LIVE.contains(this)) LIVE.add(this);
    }

    @Override
    protected void onDetachedFromWindow() {
        super.onDetachedFromWindow();
        LIVE.remove(this);
    }

    @Override
    protected void onDraw(Canvas c) {
        if (bm == null) return;
        float w = getWidth(), h = getHeight();
        float side = Math.min(w, h) * 0.74f;
        float left = (w - side) / 2f;
        float top = (h - side) / 2f;
        dst.set(left, top, left + side, top + side);

        c.save();
        c.rotate(sAngle, w / 2f, h / 2f);
        c.drawBitmap(bm, null, dst, paint);
        c.restore();
    }
}
