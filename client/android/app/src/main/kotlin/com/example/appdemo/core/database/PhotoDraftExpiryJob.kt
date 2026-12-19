package com.example.appdemo.core.database

import android.app.job.JobParameters
import android.app.job.JobService

/** Persisted OS cleanup; opening the app also checks expiry before any read. */
class PhotoDraftExpiryJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        val store = PhotoDraftStore(this)
        store.cleanupExpired()
        if (store.exists()) store.scheduleExpiry()
        return false
    }
    override fun onStopJob(params: JobParameters): Boolean = false
}
