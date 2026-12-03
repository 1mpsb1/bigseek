package com.bigseek.app;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Path;
import android.view.MotionEvent;
import android.view.View;

import java.util.Random;

/**
 * New Year decoration drawn over the session list: a small garland along the
 * top edge and gently falling snow. The view never consumes touches, so the
 * list underneath stays fully interactive.
 */
public final class FestiveView extends View {
    private static final int[] BULBS = {
            0xFFFF5A5A, 0xFFFF9D3D, 0xFFFFE066, 0xFF54E08A,
            0xFF4FD3E8, 0xFF5B87FF, 0xFFB07CFF, 0xFFFF7AC8
    };

    private static final class Flake {
        float x;
        float y;
        float r;
        float vy;
        float sway;
        float phase;
    }

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint glow = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Random random = new Random();
    private final Path garland = new Path();
    private Flake[] flakes = new Flake[0];
    private final float density;
    private long lastFrame = 0L;
    private float time = 0f;

    public FestiveView(Context context) {
        super(context);
        density = getResources().getDisplayMetrics().density;
        setClickable(false);
        setFocusable(false);
        setWillNotDraw(false);
        glow.setStyle(Paint.Style.FILL);
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        return false;
    }

    @Override
    protected void onSizeChanged(int w, int h, int oldw, int oldh) {
        super.onSizeChanged(w, h, oldw, oldh);
        lastFrame = 0L;
        makeFlakes(w, h);
        buildGarland(w);
    }

    private void makeFlakes(int w, int h) {
        int count = Math.max(34, Math.min(80, Math.round(w / (10f * density))));
        Flake[] next = new Flake[count];
        for (int i = 0; i < count; i++) {
            Flake f = new Flake();
            f.x = random.nextFloat() * Math.max(1, w);
            f.y = random.nextFloat() * Math.max(1, h);
            f.r = (0.9f + random.nextFloat() * 1.9f) * density;
            f.vy = (12f + random.nextFloat() * 42f) * density;
            f.sway = (3f + random.nextFloat() * 9f) * density;
            f.phase = random.nextFloat() * 6.283f;
            next[i] = f;
        }
        flakes = next;
    }

    private void buildGarland(int w) {
        garland.reset();
        if (w <= 0) {
            return;
        }
        float top = 2.0f * density;
        float sag = 7.0f * density;
        int steps = Math.max(24, Math.round(w / (12f * density)));
        for (int i = 0; i <= steps; i++) {
            float x = w * i / (float) steps;
            float y = top + sag * Math.abs((float) Math.sin(3.0 * Math.PI * i / steps));
            if (i == 0) {
                garland.moveTo(x, y);
            } else {
                garland.lineTo(x, y);
            }
        }
    }

    private float garlandY(float x, int w) {
        if (w <= 0) {
            return 2.0f * density;
        }
        float top = 2.0f * density;
        float sag = 7.0f * density;
        double phase = 3.0 * Math.PI * (x / w);
        return top + sag * (float) Math.abs(Math.sin(phase));
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        long now = System.nanoTime();
        float dt = lastFrame == 0L ? 0.016f : Math.min(0.05f, (now - lastFrame) / 1_000_000_000f);
        lastFrame = now;
        time += dt;

        int w = getWidth();
        int h = getHeight();
        if (w <= 0 || h <= 0) {
            return;
        }

        // Snow first, so it falls behind the garland.
        paint.setStyle(Paint.Style.FILL);
        for (Flake f : flakes) {
            f.y += f.vy * dt;
            f.x += (float) Math.sin(time * 1.4f + f.phase) * f.sway * dt;
            if (f.y - f.r > h) {
                f.y = -f.r;
                f.x = random.nextFloat() * w;
            }
            if (f.x < -f.r) {
                f.x = w + f.r;
            } else if (f.x > w + f.r) {
                f.x = -f.r;
            }
            int alpha = 120 + (int) (105 * Math.abs(Math.sin(time * 0.7f + f.phase)));
            paint.setColor(Color.WHITE);
            paint.setAlpha(alpha);
            canvas.drawCircle(f.x, f.y, f.r, paint);
        }

        // Garland wire and bulbs.
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(1.1f * density);
        paint.setColor(0xFF2F6B3A);
        paint.setAlpha(220);
        canvas.drawPath(garland, paint);

        int bulbs = Math.max(7, Math.round(w / (44f * density)));
        float bulbR = 2.3f * density;
        glow.setStyle(Paint.Style.FILL);
        for (int i = 0; i < bulbs; i++) {
            float x = w * (i + 0.5f) / bulbs;
            float y = garlandY(x, w) + 1.6f * density;
            float pulse = 0.82f + 0.18f * (float) Math.sin(time * 2.1f + i * 1.37f);
            int color = BULBS[i % BULBS.length];

            glow.setColor(color);
            glow.setAlpha((int) (46 * pulse));
            canvas.drawCircle(x, y, bulbR * 2.6f * pulse, glow);

            paint.setStyle(Paint.Style.FILL);
            paint.setColor(color);
            paint.setAlpha((int) (235 * pulse));
            canvas.drawCircle(x, y, bulbR * pulse, paint);
        }

        if (isShown()) {
            postInvalidateOnAnimation();
        }
    }
}
