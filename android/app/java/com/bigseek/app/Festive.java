package com.bigseek.app;

import android.app.Activity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.FrameLayout;

import java.util.Calendar;

/** Installs the New Year overlay on the main screen (1 Dec – 31 Jan). */
public final class Festive {
    private static final String TAG = "bigseek-festive";

    private Festive() {
    }

    public static boolean inSeason() {
        Calendar now = Calendar.getInstance();
        int month = now.get(Calendar.MONTH);
        return month == Calendar.DECEMBER || month == Calendar.JANUARY;
    }

    public static boolean enabled(Prefs prefs) {
        return prefs != null && prefs.festive && inSeason();
    }

    public static void install(Activity activity, Prefs prefs) {
        if (activity == null || !enabled(prefs)) {
            return;
        }
        ViewGroup content = activity.findViewById(android.R.id.content);
        if (content == null || content.findViewWithTag(TAG) != null) {
            return;
        }
        FestiveView view = new FestiveView(activity);
        view.setTag(TAG);
        content.addView(view, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
    }

    /** Adds the overlay when wanted, removes it when the setting is off. */
    public static void refresh(Activity activity, Prefs prefs) {
        if (activity == null) {
            return;
        }
        if (enabled(prefs)) {
            install(activity, prefs);
            return;
        }
        ViewGroup content = activity.findViewById(android.R.id.content);
        if (content != null) {
            View old = content.findViewWithTag(TAG);
            if (old != null) {
                content.removeView(old);
            }
        }
    }
}
