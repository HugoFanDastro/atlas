# Schema relationnel genere

Genere le 2026-12-03 17:34 depuis le schema du code Atlas par
`python scripts/schema_doc.py`. Ne pas editer a la main : relancer le script.

**30 tables.** Toutes ont une cle primaire `id` entiere auto-incrementee.
Les cles etrangeres sont declarees dans SQLite (`PRAGMA foreign_keys=ON`) et
verifiees par l'audit d'integrite.

## Diagramme des relations

```mermaid
erDiagram
  events ||--o{ alerts : "event_id"
  sources ||--o{ anomalies : "source_id"
  anomalies ||--o{ anomaly_reviews : "anomaly_id"
  sources ||--o{ candidates : "source_id"
  sources ||--o{ change_log : "source_id"
  sources ||--o{ citations : "source_id"
  destinations ||--o{ destinations : "parent_id"
  events ||--o{ event_date_history : "event_id"
  sources ||--o{ event_date_history : "source_id"
  missions ||--o{ events : "mission_id"
  space_objects ||--o{ events : "object_id"
  launches ||--o{ events : "launch_id"
  sources ||--o{ events : "primary_source_id"
  external_links ||--o{ external_link_checks : "link_id"
  sources ||--o{ external_links : "source_id"
  instruments ||--o{ instrument_organisations : "instrument_id"
  organisations ||--o{ instrument_organisations : "organisation_id"
  instruments ||--o{ instruments : "parent_id"
  sources ||--o{ instruments : "primary_source_id"
  organisations ||--o{ launches : "provider_organisation_id"
  missions ||--o{ launches : "mission_id"
  countries ||--o{ launches : "site_country_id"
  missions ||--o{ mission_instruments : "mission_id"
  instruments ||--o{ mission_instruments : "instrument_id"
  space_objects ||--o{ mission_instruments : "space_object_id"
  missions ||--o{ mission_launch_date_history : "mission_id"
  sources ||--o{ mission_launch_date_history : "source_id"
  missions ||--o{ mission_objectives : "mission_id"
  sources ||--o{ mission_objectives : "source_id"
  missions ||--o{ mission_organisations : "mission_id"
  organisations ||--o{ mission_organisations : "organisation_id"
  missions ||--o{ mission_phases : "mission_id"
  sources ||--o{ mission_phases : "source_id"
  missions ||--o{ mission_status_history : "mission_id"
  sources ||--o{ mission_status_history : "source_id"
  programmes ||--o{ missions : "programme_id"
  organisations ||--o{ missions : "lead_organisation_id"
  destinations ||--o{ missions : "destination_id"
  space_objects ||--o{ object_missions : "object_id"
  missions ||--o{ object_missions : "mission_id"
  countries ||--o{ organisations : "country_id"
  organisations ||--o{ organisations : "parent_id"
  organisations ||--o{ programmes : "organisation_id"
  programmes ||--o{ programmes : "parent_id"
  sources ||--o{ source_snapshots : "source_id"
  organisations ||--o{ sources : "organisation_id"
  launches ||--o{ space_objects : "launch_id"
  organisations ||--o{ space_objects : "operator_organisation_id"
  organisations ||--o{ space_objects : "manufacturer_organisation_id"
  missions ||--o{ space_objects : "mission_id"
```

## Tables

### `alerts`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `event_id` | INTEGER | non | FK | events.id |
| `offset_label` | VARCHAR(10) | non |  |  |
| `scheduled_for_utc` | DATETIME | non |  |  |
| `channel` | VARCHAR(60) | non |  |  |
| `dedupe_key` | VARCHAR(200) | non |  |  |
| `status` | VARCHAR(30) | non |  |  |
| `created_at` | DATETIME | non |  |  |
| `sent_at` | DATETIME | oui |  |  |
| `cancelled_at` | DATETIME | oui |  |  |
| `error` | TEXT | oui |  |  |

Contraintes d'unicite : dedupe_key

### `anomalies`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `fingerprint` | VARCHAR(40) | non |  |  |
| `kind` | VARCHAR(60) | non |  |  |
| `priority` | VARCHAR(10) | non |  |  |
| `entity_type` | VARCHAR(40) | oui |  |  |
| `entity_id` | INTEGER | oui |  |  |
| `related_entity_id` | INTEGER | oui |  |  |
| `title` | VARCHAR(300) | non |  |  |
| `detail` | TEXT | oui |  |  |
| `evidence` | TEXT | oui |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `status` | VARCHAR(30) | non |  |  |
| `detected_at` | DATETIME | non |  |  |
| `last_analyzed_at` | DATETIME | oui |  |  |
| `resolution_note` | TEXT | oui |  |  |
| `review_status` | VARCHAR(40) | oui |  |  |
| `review_method` | VARCHAR(60) | oui |  |  |
| `reviewed_at` | DATETIME | oui |  |  |
| `reviewed_by` | VARCHAR(80) | oui |  |  |
| `review_note` | TEXT | oui |  |  |
| `review_evidence_json` | TEXT | oui |  |  |

Contraintes d'unicite : fingerprint

Index : ix_anomalies_kind (kind)

### `anomaly_reviews`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `anomaly_id` | INTEGER | non | FK | anomalies.id |
| `reviewed_at` | DATETIME | non |  |  |
| `reviewed_by` | VARCHAR(80) | non |  |  |
| `review_status` | VARCHAR(40) | non |  |  |
| `review_method` | VARCHAR(60) | non |  |  |
| `previous_status` | VARCHAR(30) | oui |  |  |
| `new_status` | VARCHAR(30) | oui |  |  |
| `previous_resolution_note` | TEXT | oui |  |  |
| `new_resolution_note` | TEXT | oui |  |  |
| `justification` | TEXT | oui |  |  |
| `evidence_json` | TEXT | oui |  |  |

Index : ix_anomaly_reviews_anomaly_id (anomaly_id)

### `candidates`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `fingerprint` | VARCHAR(40) | non |  |  |
| `kind` | VARCHAR(40) | non |  |  |
| `name` | VARCHAR(300) | non |  |  |
| `payload_json` | TEXT | oui |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `external_ref` | VARCHAR(300) | oui |  |  |
| `detected_at` | DATETIME | non |  |  |
| `status` | VARCHAR(30) | non |  |  |
| `review_note` | TEXT | oui |  |  |
| `reviewed_at` | DATETIME | oui |  |  |

Contraintes d'unicite : fingerprint

### `change_log`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `entity_type` | VARCHAR(40) | non |  |  |
| `entity_id` | INTEGER | non |  |  |
| `field_name` | VARCHAR(60) | non |  |  |
| `old_value` | TEXT | oui |  |  |
| `new_value` | TEXT | oui |  |  |
| `change_type` | VARCHAR(40) | non |  |  |
| `detected_at` | DATETIME | non |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `confidence` | VARCHAR(1) | non |  |  |
| `applied_by` | VARCHAR(80) | non |  |  |
| `review_status` | VARCHAR(40) | non |  |  |
| `note` | TEXT | oui |  |  |

### `citations`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `entity_type` | VARCHAR(40) | non |  |  |
| `entity_id` | INTEGER | non |  |  |
| `field_name` | VARCHAR(60) | non |  |  |
| `source_id` | INTEGER | non | FK | sources.id |
| `note` | TEXT | oui |  |  |
| `confidence` | VARCHAR(1) | non |  |  |
| `retrieved_at` | DATETIME | non |  |  |

Contraintes d'unicite : entity_type, entity_id, field_name, source_id

### `collection_runs`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `collector` | VARCHAR(80) | non |  |  |
| `target` | VARCHAR(400) | oui |  |  |
| `started_at` | DATETIME | non |  |  |
| `finished_at` | DATETIME | oui |  |  |
| `status` | VARCHAR(30) | non |  |  |
| `http_status` | INTEGER | oui |  |  |
| `items_seen` | INTEGER | non |  |  |
| `changes_detected` | INTEGER | non |  |  |
| `error` | TEXT | oui |  |  |
| `snapshot_path` | VARCHAR(400) | oui |  |  |
| `snapshot_sha256` | VARCHAR(64) | oui |  |  |
| `note` | TEXT | oui |  |  |

### `countries`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `iso2` | VARCHAR(3) | non |  |  |
| `name_fr` | VARCHAR(120) | non |  |  |
| `name_en` | VARCHAR(120) | oui |  |  |
| `is_current` | BOOLEAN | non |  |  |
| `note` | TEXT | oui |  |  |

Contraintes d'unicite : iso2

### `coverage_snapshots`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `generated_at` | DATETIME | non |  |  |
| `dimension` | VARCHAR(40) | non |  |  |
| `bucket` | VARCHAR(80) | non |  |  |
| `metrics_json` | TEXT | non |  |  |
| `method_note` | TEXT | oui |  |  |

### `destinations`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(120) | non |  |  |
| `name` | VARCHAR(160) | non |  |  |
| `body_type` | VARCHAR(40) | non |  |  |
| `parent_id` | INTEGER | oui | FK | destinations.id |

Contraintes d'unicite : slug

### `event_date_history`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `event_id` | INTEGER | non | FK | events.id |
| `field_name` | VARCHAR(60) | non |  |  |
| `old_value` | VARCHAR(80) | oui |  |  |
| `new_value` | VARCHAR(80) | oui |  |  |
| `detected_at` | DATETIME | non |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `confidence` | VARCHAR(1) | non |  |  |
| `reason` | TEXT | oui |  |  |

### `events`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `mission_id` | INTEGER | oui | FK | missions.id |
| `object_id` | INTEGER | oui | FK | space_objects.id |
| `launch_id` | INTEGER | oui | FK | launches.id |
| `event_type` | VARCHAR(60) | non |  |  |
| `name` | VARCHAR(240) | non |  |  |
| `description` | TEXT | oui |  |  |
| `importance` | VARCHAR(20) | non |  |  |
| `planned_date_original` | DATE | oui |  |  |
| `planned_date_current` | DATE | oui |  |  |
| `actual_datetime_utc` | DATETIME | oui |  |  |
| `timezone` | VARCHAR(60) | oui |  |  |
| `date_precision` | VARCHAR(20) | non |  |  |
| `date_qualifier` | VARCHAR(40) | non |  |  |
| `confirmation_status` | VARCHAR(40) | non |  |  |
| `primary_source_id` | INTEGER | oui | FK | sources.id |
| `published_at` | DATE | oui |  |  |
| `collected_at` | DATETIME | oui |  |  |
| `last_verified_at` | DATETIME | oui |  |  |
| `notes` | TEXT | oui |  |  |
| `canonical_event_id` | INTEGER | oui |  |  |

Index : ix_events_canonical_event_id (canonical_event_id)

### `external_link_checks`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `link_id` | INTEGER | non | FK | external_links.id |
| `checked_at` | DATETIME | non |  |  |
| `http_status` | INTEGER | oui |  |  |
| `result` | VARCHAR(50) | non |  |  |
| `relevance` | VARCHAR(30) | oui |  |  |
| `final_url` | VARCHAR(600) | oui |  |  |
| `content_type` | VARCHAR(120) | oui |  |  |
| `is_pdf` | BOOLEAN | non |  |  |
| `note` | TEXT | oui |  |  |

Index : ix_external_link_checks_link_id (link_id)

### `external_links`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `entity_type` | VARCHAR(40) | non |  |  |
| `entity_id` | INTEGER | non |  |  |
| `url` | VARCHAR(600) | non |  |  |
| `title` | VARCHAR(300) | non |  |  |
| `link_type` | VARCHAR(40) | non |  |  |
| `publisher` | VARCHAR(200) | oui |  |  |
| `is_official` | BOOLEAN | non |  |  |
| `verified_at` | DATETIME | oui |  |  |
| `http_status` | INTEGER | oui |  |  |
| `verification_result` | VARCHAR(50) | oui |  |  |
| `relevance` | VARCHAR(30) | oui |  |  |
| `final_url` | VARCHAR(600) | oui |  |  |
| `content_type` | VARCHAR(120) | oui |  |  |
| `is_pdf` | BOOLEAN | non |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `notes` | TEXT | oui |  |  |

Contraintes d'unicite : entity_type, entity_id, url

Index : ix_external_links_entity_id (entity_id); ix_external_links_entity_type (entity_type)

### `instrument_organisations`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `instrument_id` | INTEGER | non | FK | instruments.id |
| `organisation_id` | INTEGER | non | FK | organisations.id |
| `role` | VARCHAR(40) | non |  |  |
| `note` | TEXT | oui |  |  |

Contraintes d'unicite : instrument_id, organisation_id, role

Index : ix_instrument_organisations_instrument_id (instrument_id)

### `instruments`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(180) | non |  |  |
| `name` | VARCHAR(240) | non |  |  |
| `acronym` | VARCHAR(60) | oui |  |  |
| `instrument_type` | VARCHAR(60) | non |  |  |
| `component_class` | VARCHAR(50) | non |  |  |
| `parent_id` | INTEGER | oui | FK | instruments.id |
| `principle` | TEXT | oui |  |  |
| `measurement` | TEXT | oui |  |  |
| `science_objective` | TEXT | oui |  |  |
| `status` | VARCHAR(40) | non |  |  |
| `primary_source_id` | INTEGER | oui | FK | sources.id |
| `confidence` | VARCHAR(1) | non |  |  |
| `notes` | TEXT | oui |  |  |

Contraintes d'unicite : slug

### `launches`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(200) | non |  |  |
| `name` | VARCHAR(240) | non |  |  |
| `designator` | VARCHAR(40) | oui |  |  |
| `external_id` | VARCHAR(120) | oui |  |  |
| `provider_organisation_id` | INTEGER | oui | FK | organisations.id |
| `mission_id` | INTEGER | oui | FK | missions.id |
| `vehicle` | VARCHAR(120) | oui |  |  |
| `vehicle_family` | VARCHAR(80) | oui |  |  |
| `pad` | VARCHAR(160) | oui |  |  |
| `site` | VARCHAR(200) | oui |  |  |
| `site_country_id` | INTEGER | oui | FK | countries.id |
| `launch_datetime_utc` | DATETIME | oui |  |  |
| `date_precision` | VARCHAR(20) | non |  |  |
| `date_qualifier` | VARCHAR(40) | non |  |  |
| `window_start_utc` | DATETIME | oui |  |  |
| `window_end_utc` | DATETIME | oui |  |  |
| `status` | VARCHAR(40) | non |  |  |
| `launch_type` | VARCHAR(40) | non |  |  |
| `outcome` | VARCHAR(40) | oui |  |  |
| `confidence` | VARCHAR(1) | non |  |  |
| `notes` | TEXT | oui |  |  |
| `last_verified_at` | DATETIME | oui |  |  |

Contraintes d'unicite : slug

Index : ix_launches_designator (designator); ix_launches_external_id (external_id)

### `mission_instruments`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `mission_id` | INTEGER | non | FK | missions.id |
| `instrument_id` | INTEGER | non | FK | instruments.id |
| `space_object_id` | INTEGER | oui | FK | space_objects.id |
| `role` | VARCHAR(80) | oui |  |  |
| `note` | TEXT | oui |  |  |

Contraintes d'unicite : mission_id, instrument_id, space_object_id

Index : ix_mission_instruments_instrument_id (instrument_id); ix_mission_instruments_mission_id (mission_id)

### `mission_launch_date_history`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `mission_id` | INTEGER | non | FK | missions.id |
| `planned_date` | DATE | oui |  |  |
| `date_precision` | VARCHAR(20) | non |  |  |
| `status` | VARCHAR(40) | non |  |  |
| `date_qualifier` | VARCHAR(40) | non |  |  |
| `date_kind` | VARCHAR(40) | non |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `published_at` | DATE | oui |  |  |
| `confidence` | VARCHAR(1) | non |  |  |
| `recorded_at` | DATETIME | non |  |  |
| `superseded_at` | DATETIME | oui |  |  |
| `reason` | TEXT | oui |  |  |

Index : ix_mission_launch_date_history_mission_id (mission_id)

### `mission_objectives`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `mission_id` | INTEGER | non | FK | missions.id |
| `objective_type` | VARCHAR(40) | non |  |  |
| `stage` | VARCHAR(20) | non |  |  |
| `description` | TEXT | non |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `confidence` | VARCHAR(1) | non |  |  |
| `note` | TEXT | oui |  |  |

Contraintes d'unicite : mission_id, stage, objective_type, description

Index : ix_mission_objectives_mission_id (mission_id)

### `mission_organisations`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `mission_id` | INTEGER | non | FK | missions.id |
| `organisation_id` | INTEGER | non | FK | organisations.id |
| `role` | VARCHAR(40) | non |  |  |
| `note` | TEXT | oui |  |  |

Contraintes d'unicite : mission_id, organisation_id, role

### `mission_phases`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `mission_id` | INTEGER | non | FK | missions.id |
| `phase` | VARCHAR(40) | non |  |  |
| `start_date` | DATE | oui |  |  |
| `end_date` | DATE | oui |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `note` | TEXT | oui |  |  |

Contraintes d'unicite : mission_id, phase, start_date

Index : ix_mission_phases_mission_id (mission_id)

### `mission_status_history`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `mission_id` | INTEGER | non | FK | missions.id |
| `old_status` | VARCHAR(40) | oui |  |  |
| `new_status` | VARCHAR(40) | non |  |  |
| `changed_at` | DATETIME | non |  |  |
| `reason` | TEXT | oui |  |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `confidence` | VARCHAR(1) | non |  |  |

Index : ix_mission_status_history_mission_id (mission_id)

### `missions`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(160) | non |  |  |
| `name` | VARCHAR(240) | non |  |  |
| `official_name` | VARCHAR(240) | oui |  |  |
| `acronym` | VARCHAR(60) | oui |  |  |
| `aliases_json` | TEXT | oui |  |  |
| `programme_id` | INTEGER | oui | FK | programmes.id |
| `lead_organisation_id` | INTEGER | oui | FK | organisations.id |
| `destination_id` | INTEGER | oui | FK | destinations.id |
| `category` | VARCHAR(80) | oui |  |  |
| `subcategory` | VARCHAR(80) | oui |  |  |
| `mission_type` | VARCHAR(80) | oui |  |  |
| `description` | TEXT | oui |  |  |
| `objectives_primary` | TEXT | oui |  |  |
| `objectives_secondary` | TEXT | oui |  |  |
| `science_questions` | TEXT | oui |  |  |
| `operations_summary` | TEXT | oui |  |  |
| `architecture_summary` | TEXT | oui |  |  |
| `expected_results` | TEXT | oui |  |  |
| `results` | TEXT | oui |  |  |
| `information_gaps` | TEXT | oui |  |  |
| `status` | VARCHAR(40) | non |  |  |
| `outcome` | VARCHAR(40) | oui |  |  |
| `phase` | VARCHAR(60) | oui |  |  |
| `confidence` | VARCHAR(1) | non |  |  |
| `object_absence_reason` | VARCHAR(60) | oui |  |  |
| `object_absence_note` | TEXT | oui |  |  |
| `announced_at` | DATE | oui |  |  |
| `approved_at` | DATE | oui |  |  |
| `funded_at` | DATE | oui |  |  |
| `development_start_at` | DATE | oui |  |  |
| `launch_planned_at` | DATE | oui |  |  |
| `launch_actual_at` | DATE | oui |  |  |
| `end_planned_at` | DATE | oui |  |  |
| `end_actual_at` | DATE | oui |  |  |
| `launch_planned_precision` | VARCHAR(20) | non |  |  |
| `launch_actual_precision` | VARCHAR(20) | non |  |  |
| `end_planned_precision` | VARCHAR(20) | non |  |  |
| `end_actual_precision` | VARCHAR(20) | non |  |  |
| `last_verified_at` | DATETIME | oui |  |  |
| `created_at` | DATETIME | non |  |  |
| `updated_at` | DATETIME | non |  |  |
| `notes` | TEXT | oui |  |  |

Contraintes d'unicite : slug

### `object_missions`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `object_id` | INTEGER | non | FK | space_objects.id |
| `mission_id` | INTEGER | non | FK | missions.id |
| `role` | VARCHAR(40) | non |  |  |

Contraintes d'unicite : object_id, mission_id, role

### `organisations`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(160) | non |  |  |
| `name` | VARCHAR(240) | non |  |  |
| `name_fr` | VARCHAR(240) | oui |  |  |
| `acronym` | VARCHAR(40) | oui |  |  |
| `org_type` | VARCHAR(40) | non |  |  |
| `country_id` | INTEGER | oui | FK | countries.id |
| `founded_year` | INTEGER | oui |  |  |
| `website` | VARCHAR(400) | oui |  |  |
| `description` | TEXT | oui |  |  |
| `parent_id` | INTEGER | oui | FK | organisations.id |
| `note` | TEXT | oui |  |  |

Contraintes d'unicite : slug

### `programmes`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(160) | non |  |  |
| `name` | VARCHAR(240) | non |  |  |
| `name_fr` | VARCHAR(240) | oui |  |  |
| `organisation_id` | INTEGER | oui | FK | organisations.id |
| `category` | VARCHAR(80) | oui |  |  |
| `description` | TEXT | oui |  |  |
| `status` | VARCHAR(40) | oui |  |  |
| `start_year` | INTEGER | oui |  |  |
| `end_year` | INTEGER | oui |  |  |
| `parent_id` | INTEGER | oui | FK | programmes.id |

Contraintes d'unicite : slug

### `source_snapshots`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `source_id` | INTEGER | oui | FK | sources.id |
| `url` | VARCHAR(600) | non |  |  |
| `fetched_at` | DATETIME | non |  |  |
| `http_status` | INTEGER | oui |  |  |
| `sha256` | VARCHAR(64) | non |  |  |
| `path` | VARCHAR(400) | oui |  |  |
| `byte_size` | INTEGER | oui |  |  |
| `changed` | BOOLEAN | non |  |  |

### `sources`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(160) | non |  |  |
| `title` | VARCHAR(300) | non |  |  |
| `organisation` | VARCHAR(200) | oui |  |  |
| `organisation_id` | INTEGER | oui | FK | organisations.id |
| `url` | VARCHAR(600) | non |  |  |
| `source_type` | VARCHAR(40) | non |  |  |
| `level` | VARCHAR(1) | non |  |  |
| `temporal_coverage` | VARCHAR(200) | oui |  |  |
| `access_method` | VARCHAR(200) | oui |  |  |
| `update_frequency` | VARCHAR(80) | oui |  |  |
| `reliability_note` | TEXT | oui |  |  |
| `limitations` | TEXT | oui |  |  |
| `last_checked_at` | DATETIME | oui |  |  |
| `last_http_status` | INTEGER | oui |  |  |
| `last_check_note` | TEXT | oui |  |  |
| `is_active` | BOOLEAN | non |  |  |

Contraintes d'unicite : slug

### `space_objects`

| Colonne | Type | NULL | Cle | Reference |
| --- | --- | --- | --- | --- |
| `id` | INTEGER | non | PK |  |
| `slug` | VARCHAR(200) | non |  |  |
| `name` | VARCHAR(240) | non |  |  |
| `object_type` | VARCHAR(40) | non |  |  |
| `cospar_id` | VARCHAR(40) | oui |  |  |
| `norad_id` | VARCHAR(20) | oui |  |  |
| `intl_designator` | VARCHAR(40) | oui |  |  |
| `launch_id` | INTEGER | oui | FK | launches.id |
| `operator_organisation_id` | INTEGER | oui | FK | organisations.id |
| `manufacturer_organisation_id` | INTEGER | oui | FK | organisations.id |
| `mission_id` | INTEGER | oui | FK | missions.id |
| `mass_kg` | FLOAT | oui |  |  |
| `dimensions` | VARCHAR(200) | oui |  |  |
| `orbit_class` | VARCHAR(60) | oui |  |  |
| `orbit_details` | VARCHAR(240) | oui |  |  |
| `status` | VARCHAR(60) | oui |  |  |
| `launch_date` | DATE | oui |  |  |
| `decay_date` | DATE | oui |  |  |
| `confidence` | VARCHAR(1) | non |  |  |
| `notes` | TEXT | oui |  |  |
| `last_verified_at` | DATETIME | oui |  |  |

Contraintes d'unicite : slug

Index : ix_space_objects_cospar_id (cospar_id); ix_space_objects_norad_id (norad_id)
