package com.example.appdemo;

import androidx.health.connect.client.records.metadata.DataOrigin;
import androidx.health.connect.client.records.metadata.Device;
import androidx.health.connect.client.records.metadata.Metadata;
import java.time.Instant;

/** Synthetic values for the bundled 1.1.0 SDK's JVM-visible metadata constructor. */
public final class HealthRecordFixtures {
    public static Metadata metadata(String id, long version) {
        return new Metadata(Metadata.RECORDING_METHOD_AUTOMATICALLY_RECORDED, id,
            new DataOrigin("qa.synthetic.scale"), Instant.parse("2020-01-01T08:00:00Z"),
            "synthetic-client-id", version, new Device(Device.TYPE_SCALE, "Synthetic", "Scale"));
    }
}
