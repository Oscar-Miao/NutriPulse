"""Declared source metadata for disposable synthetic Health Connect records."""


def source_origin(revision=1, app='qa.synthetic.scale', record='source-weight'):
    return {'record_id': record, 'app_id': app, 'last_modified_at': f'2020-01-01T0{revision}:00:00Z',
            'client_record_id': record, 'client_record_version': revision, 'recording_method': 2,
            'device': {'type': 5, 'manufacturer': 'Synthetic', 'model': 'Scale'}}
