package cn.cutpilot.controller;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.util.AttributeSet;
import android.view.View;

public final class InkWaveView extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path path = new Path();

    public InkWaveView(Context context, AttributeSet attrs) {
        super(context, attrs);
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeJoin(Paint.Join.ROUND);
        paint.setStrokeWidth(dp(2.25f));
        paint.setColor(0xFF60A5FA);
        setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
    }


    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        float width = getWidth();
        float middle = getHeight() * 0.52f;
        path.reset();
        path.moveTo(0, middle);
        point(width, 0.12f, middle, 0.00f);
        point(width, 0.17f, middle, -0.30f);
        point(width, 0.22f, middle, 0.34f);
        point(width, 0.27f, middle, -0.14f);
        point(width, 0.32f, middle, 0.10f);
        point(width, 0.45f, middle, 0.00f);
        point(width, 0.50f, middle, -0.18f);
        point(width, 0.55f, middle, 0.26f);
        point(width, 0.61f, middle, -0.42f);
        point(width, 0.66f, middle, 0.30f);
        point(width, 0.71f, middle, 0.00f);
        point(width, 0.84f, middle, 0.00f);
        point(width, 0.88f, middle, -0.16f);
        point(width, 0.92f, middle, 0.18f);
        point(width, 0.96f, middle, -0.08f);
        point(width, 1.00f, middle, 0.00f);
        canvas.drawPath(path, paint);
    }

    private void point(float width, float xRatio, float middle, float amplitudeRatio) {
        path.lineTo(width * xRatio, middle + getHeight() * amplitudeRatio);
    }

    private float dp(float value) {
        return value * getResources().getDisplayMetrics().density;
    }
}
