package com.luminaled.app

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews

class LeeeedWidgetProvider : AppWidgetProvider() {
    companion object {
        const val ACTION_TOGGLE = "com.luminaled.app.WIDGET_TOGGLE"
        const val ACTION_ROUGE = "com.luminaled.app.WIDGET_ROUGE"
        const val ACTION_NEWYEAR = "com.luminaled.app.WIDGET_NEWYEAR"
        const val ACTION_DAY = "com.luminaled.app.WIDGET_DAY"
        const val ACTION_CINEMA = "com.luminaled.app.WIDGET_CINEMA"

        fun refreshAll(context: Context) {
            val mgr = AppWidgetManager.getInstance(context)
            val ids = mgr.getAppWidgetIds(ComponentName(context, LeeeedWidgetProvider::class.java))
            if (ids.isNotEmpty()) {
                val i = Intent(context, LeeeedWidgetProvider::class.java).apply {
                    action = AppWidgetManager.ACTION_APPWIDGET_UPDATE
                    putExtra(AppWidgetManager.EXTRA_APPWIDGET_IDS, ids)
                }
                context.sendBroadcast(i)
            }
        }
    }

    private fun makePending(context: Context, action: String, reqCode: Int): PendingIntent {
        val intent = Intent(context, LeeeedWidgetProvider::class.java).apply { this.action = action }
        return PendingIntent.getBroadcast(
            context,
            reqCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
    }

    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        val ctrl = LuminaAppCore.get(context)
        for (id in appWidgetIds) {
            val views = RemoteViews(context.packageName, R.layout.widget_leeeed)
            views.setTextViewText(R.id.w_btn_power, if (ctrl.power) "⏻ Вкл" else "⏻ Выкл")
            views.setOnClickPendingIntent(R.id.w_btn_power, makePending(context, ACTION_TOGGLE, 101))
            views.setOnClickPendingIntent(R.id.w_btn_rouge, makePending(context, ACTION_ROUGE, 102))
            views.setOnClickPendingIntent(R.id.w_btn_ny, makePending(context, ACTION_NEWYEAR, 103))
            views.setOnClickPendingIntent(R.id.w_btn_day, makePending(context, ACTION_DAY, 104))
            views.setOnClickPendingIntent(R.id.w_btn_cinema, makePending(context, ACTION_CINEMA, 105))
            appWidgetManager.updateAppWidget(id, views)
        }
    }

    override fun onReceive(context: Context, intent: Intent) {
        super.onReceive(context, intent)
        val act = intent.action ?: return
        val key = when (act) {
            ACTION_TOGGLE -> "toggle"
            ACTION_ROUGE -> "rouge"
            ACTION_NEWYEAR -> "newyear"
            ACTION_DAY -> "day"
            ACTION_CINEMA -> "cinema"
            else -> null
        }
        if (key != null) {
            QuickActionDispatcher.executeAction(context.applicationContext, key)
            refreshAll(context.applicationContext)
        }
    }
}
