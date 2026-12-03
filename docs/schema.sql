-- Schema SQLite genere par scripts/schema_doc.py
-- 2026-12-03 17:34

-- alerts
CREATE TABLE alerts (
	id INTEGER NOT NULL, 
	event_id INTEGER NOT NULL, 
	offset_label VARCHAR(10) NOT NULL, 
	scheduled_for_utc DATETIME NOT NULL, 
	channel VARCHAR(60) NOT NULL, 
	dedupe_key VARCHAR(200) NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	created_at DATETIME NOT NULL, 
	sent_at DATETIME, 
	cancelled_at DATETIME, 
	error TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(event_id) REFERENCES events (id) ON DELETE CASCADE, 
	UNIQUE (dedupe_key)
);

-- anomalies
CREATE TABLE anomalies (
	id INTEGER NOT NULL, 
	fingerprint VARCHAR(40) NOT NULL, 
	kind VARCHAR(60) NOT NULL, 
	priority VARCHAR(10) NOT NULL, 
	entity_type VARCHAR(40), 
	entity_id INTEGER, 
	related_entity_id INTEGER, 
	title VARCHAR(300) NOT NULL, 
	detail TEXT, 
	evidence TEXT, 
	source_id INTEGER, 
	status VARCHAR(30) NOT NULL, 
	detected_at DATETIME NOT NULL, 
	last_analyzed_at DATETIME, 
	resolution_note TEXT, 
	review_status VARCHAR(40), 
	review_method VARCHAR(60), 
	reviewed_at DATETIME, 
	reviewed_by VARCHAR(80), 
	review_note TEXT, 
	review_evidence_json TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (fingerprint), 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- anomaly_reviews
CREATE TABLE anomaly_reviews (
	id INTEGER NOT NULL, 
	anomaly_id INTEGER NOT NULL, 
	reviewed_at DATETIME NOT NULL, 
	reviewed_by VARCHAR(80) NOT NULL, 
	review_status VARCHAR(40) NOT NULL, 
	review_method VARCHAR(60) NOT NULL, 
	previous_status VARCHAR(30), 
	new_status VARCHAR(30), 
	previous_resolution_note TEXT, 
	new_resolution_note TEXT, 
	justification TEXT, 
	evidence_json TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(anomaly_id) REFERENCES anomalies (id) ON DELETE CASCADE
);

-- candidates
CREATE TABLE candidates (
	id INTEGER NOT NULL, 
	fingerprint VARCHAR(40) NOT NULL, 
	kind VARCHAR(40) NOT NULL, 
	name VARCHAR(300) NOT NULL, 
	payload_json TEXT, 
	source_id INTEGER, 
	external_ref VARCHAR(300), 
	detected_at DATETIME NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	review_note TEXT, 
	reviewed_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (fingerprint), 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- change_log
CREATE TABLE change_log (
	id INTEGER NOT NULL, 
	entity_type VARCHAR(40) NOT NULL, 
	entity_id INTEGER NOT NULL, 
	field_name VARCHAR(60) NOT NULL, 
	old_value TEXT, 
	new_value TEXT, 
	change_type VARCHAR(40) NOT NULL, 
	detected_at DATETIME NOT NULL, 
	source_id INTEGER, 
	confidence VARCHAR(1) NOT NULL, 
	applied_by VARCHAR(80) NOT NULL, 
	review_status VARCHAR(40) NOT NULL, 
	note TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- citations
CREATE TABLE citations (
	id INTEGER NOT NULL, 
	entity_type VARCHAR(40) NOT NULL, 
	entity_id INTEGER NOT NULL, 
	field_name VARCHAR(60) NOT NULL, 
	source_id INTEGER NOT NULL, 
	note TEXT, 
	confidence VARCHAR(1) NOT NULL, 
	retrieved_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (entity_type, entity_id, field_name, source_id), 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- collection_runs
CREATE TABLE collection_runs (
	id INTEGER NOT NULL, 
	collector VARCHAR(80) NOT NULL, 
	target VARCHAR(400), 
	started_at DATETIME NOT NULL, 
	finished_at DATETIME, 
	status VARCHAR(30) NOT NULL, 
	http_status INTEGER, 
	items_seen INTEGER NOT NULL, 
	changes_detected INTEGER NOT NULL, 
	error TEXT, 
	snapshot_path VARCHAR(400), 
	snapshot_sha256 VARCHAR(64), 
	note TEXT, 
	PRIMARY KEY (id)
);

-- countries
CREATE TABLE countries (
	id INTEGER NOT NULL, 
	iso2 VARCHAR(3) NOT NULL, 
	name_fr VARCHAR(120) NOT NULL, 
	name_en VARCHAR(120), 
	is_current BOOLEAN NOT NULL, 
	note TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (iso2)
);

-- coverage_snapshots
CREATE TABLE coverage_snapshots (
	id INTEGER NOT NULL, 
	generated_at DATETIME NOT NULL, 
	dimension VARCHAR(40) NOT NULL, 
	bucket VARCHAR(80) NOT NULL, 
	metrics_json TEXT NOT NULL, 
	method_note TEXT, 
	PRIMARY KEY (id)
);

-- destinations
CREATE TABLE destinations (
	id INTEGER NOT NULL, 
	slug VARCHAR(120) NOT NULL, 
	name VARCHAR(160) NOT NULL, 
	body_type VARCHAR(40) NOT NULL, 
	parent_id INTEGER, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(parent_id) REFERENCES destinations (id)
);

-- event_date_history
CREATE TABLE event_date_history (
	id INTEGER NOT NULL, 
	event_id INTEGER NOT NULL, 
	field_name VARCHAR(60) NOT NULL, 
	old_value VARCHAR(80), 
	new_value VARCHAR(80), 
	detected_at DATETIME NOT NULL, 
	source_id INTEGER, 
	confidence VARCHAR(1) NOT NULL, 
	reason TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(event_id) REFERENCES events (id) ON DELETE CASCADE, 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- events
CREATE TABLE events (
	id INTEGER NOT NULL, 
	mission_id INTEGER, 
	object_id INTEGER, 
	launch_id INTEGER, 
	event_type VARCHAR(60) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	description TEXT, 
	importance VARCHAR(20) NOT NULL, 
	planned_date_original DATE, 
	planned_date_current DATE, 
	actual_datetime_utc DATETIME, 
	timezone VARCHAR(60), 
	date_precision VARCHAR(20) NOT NULL, 
	date_qualifier VARCHAR(40) NOT NULL, 
	confirmation_status VARCHAR(40) NOT NULL, 
	primary_source_id INTEGER, 
	published_at DATE, 
	collected_at DATETIME, 
	last_verified_at DATETIME, 
	notes TEXT, 
	canonical_event_id INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(mission_id) REFERENCES missions (id), 
	FOREIGN KEY(object_id) REFERENCES space_objects (id), 
	FOREIGN KEY(launch_id) REFERENCES launches (id), 
	FOREIGN KEY(primary_source_id) REFERENCES sources (id)
);

-- external_link_checks
CREATE TABLE external_link_checks (
	id INTEGER NOT NULL, 
	link_id INTEGER NOT NULL, 
	checked_at DATETIME NOT NULL, 
	http_status INTEGER, 
	result VARCHAR(50) NOT NULL, 
	relevance VARCHAR(30), 
	final_url VARCHAR(600), 
	content_type VARCHAR(120), 
	is_pdf BOOLEAN NOT NULL, 
	note TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(link_id) REFERENCES external_links (id) ON DELETE CASCADE
);

-- external_links
CREATE TABLE external_links (
	id INTEGER NOT NULL, 
	entity_type VARCHAR(40) NOT NULL, 
	entity_id INTEGER NOT NULL, 
	url VARCHAR(600) NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	link_type VARCHAR(40) NOT NULL, 
	publisher VARCHAR(200), 
	is_official BOOLEAN NOT NULL, 
	verified_at DATETIME, 
	http_status INTEGER, 
	verification_result VARCHAR(50), 
	relevance VARCHAR(30), 
	final_url VARCHAR(600), 
	content_type VARCHAR(120), 
	is_pdf BOOLEAN NOT NULL, 
	source_id INTEGER, 
	notes TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (entity_type, entity_id, url), 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- instrument_organisations
CREATE TABLE instrument_organisations (
	id INTEGER NOT NULL, 
	instrument_id INTEGER NOT NULL, 
	organisation_id INTEGER NOT NULL, 
	role VARCHAR(40) NOT NULL, 
	note TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (instrument_id, organisation_id, role), 
	FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE CASCADE, 
	FOREIGN KEY(organisation_id) REFERENCES organisations (id)
);

-- instruments
CREATE TABLE instruments (
	id INTEGER NOT NULL, 
	slug VARCHAR(180) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	acronym VARCHAR(60), 
	instrument_type VARCHAR(60) NOT NULL, 
	component_class VARCHAR(50) NOT NULL, 
	parent_id INTEGER, 
	principle TEXT, 
	measurement TEXT, 
	science_objective TEXT, 
	status VARCHAR(40) NOT NULL, 
	primary_source_id INTEGER, 
	confidence VARCHAR(1) NOT NULL, 
	notes TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(parent_id) REFERENCES instruments (id), 
	FOREIGN KEY(primary_source_id) REFERENCES sources (id)
);

-- launches
CREATE TABLE launches (
	id INTEGER NOT NULL, 
	slug VARCHAR(200) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	designator VARCHAR(40), 
	external_id VARCHAR(120), 
	provider_organisation_id INTEGER, 
	mission_id INTEGER, 
	vehicle VARCHAR(120), 
	vehicle_family VARCHAR(80), 
	pad VARCHAR(160), 
	site VARCHAR(200), 
	site_country_id INTEGER, 
	launch_datetime_utc DATETIME, 
	date_precision VARCHAR(20) NOT NULL, 
	date_qualifier VARCHAR(40) NOT NULL, 
	window_start_utc DATETIME, 
	window_end_utc DATETIME, 
	status VARCHAR(40) NOT NULL, 
	launch_type VARCHAR(40) NOT NULL, 
	outcome VARCHAR(40), 
	confidence VARCHAR(1) NOT NULL, 
	notes TEXT, 
	last_verified_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(provider_organisation_id) REFERENCES organisations (id), 
	FOREIGN KEY(mission_id) REFERENCES missions (id), 
	FOREIGN KEY(site_country_id) REFERENCES countries (id)
);

-- mission_instruments
CREATE TABLE mission_instruments (
	id INTEGER NOT NULL, 
	mission_id INTEGER NOT NULL, 
	instrument_id INTEGER NOT NULL, 
	space_object_id INTEGER, 
	role VARCHAR(80), 
	note TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (mission_id, instrument_id, space_object_id), 
	FOREIGN KEY(mission_id) REFERENCES missions (id) ON DELETE CASCADE, 
	FOREIGN KEY(instrument_id) REFERENCES instruments (id) ON DELETE CASCADE, 
	FOREIGN KEY(space_object_id) REFERENCES space_objects (id)
);

-- mission_launch_date_history
CREATE TABLE mission_launch_date_history (
	id INTEGER NOT NULL, 
	mission_id INTEGER NOT NULL, 
	planned_date DATE, 
	date_precision VARCHAR(20) NOT NULL, 
	status VARCHAR(40) NOT NULL, 
	date_qualifier VARCHAR(40) NOT NULL, 
	date_kind VARCHAR(40) NOT NULL, 
	source_id INTEGER, 
	published_at DATE, 
	confidence VARCHAR(1) NOT NULL, 
	recorded_at DATETIME NOT NULL, 
	superseded_at DATETIME, 
	reason TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(mission_id) REFERENCES missions (id) ON DELETE CASCADE, 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- mission_objectives
CREATE TABLE mission_objectives (
	id INTEGER NOT NULL, 
	mission_id INTEGER NOT NULL, 
	objective_type VARCHAR(40) NOT NULL, 
	stage VARCHAR(20) NOT NULL, 
	description TEXT NOT NULL, 
	source_id INTEGER, 
	confidence VARCHAR(1) NOT NULL, 
	note TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (mission_id, stage, objective_type, description), 
	FOREIGN KEY(mission_id) REFERENCES missions (id) ON DELETE CASCADE, 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- mission_organisations
CREATE TABLE mission_organisations (
	id INTEGER NOT NULL, 
	mission_id INTEGER NOT NULL, 
	organisation_id INTEGER NOT NULL, 
	role VARCHAR(40) NOT NULL, 
	note TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (mission_id, organisation_id, role), 
	FOREIGN KEY(mission_id) REFERENCES missions (id) ON DELETE CASCADE, 
	FOREIGN KEY(organisation_id) REFERENCES organisations (id)
);

-- mission_phases
CREATE TABLE mission_phases (
	id INTEGER NOT NULL, 
	mission_id INTEGER NOT NULL, 
	phase VARCHAR(40) NOT NULL, 
	start_date DATE, 
	end_date DATE, 
	source_id INTEGER, 
	note TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (mission_id, phase, start_date), 
	FOREIGN KEY(mission_id) REFERENCES missions (id) ON DELETE CASCADE, 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- mission_status_history
CREATE TABLE mission_status_history (
	id INTEGER NOT NULL, 
	mission_id INTEGER NOT NULL, 
	old_status VARCHAR(40), 
	new_status VARCHAR(40) NOT NULL, 
	changed_at DATETIME NOT NULL, 
	reason TEXT, 
	source_id INTEGER, 
	confidence VARCHAR(1) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(mission_id) REFERENCES missions (id) ON DELETE CASCADE, 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- missions
CREATE TABLE missions (
	id INTEGER NOT NULL, 
	slug VARCHAR(160) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	official_name VARCHAR(240), 
	acronym VARCHAR(60), 
	aliases_json TEXT, 
	programme_id INTEGER, 
	lead_organisation_id INTEGER, 
	destination_id INTEGER, 
	category VARCHAR(80), 
	subcategory VARCHAR(80), 
	mission_type VARCHAR(80), 
	description TEXT, 
	objectives_primary TEXT, 
	objectives_secondary TEXT, 
	science_questions TEXT, 
	operations_summary TEXT, 
	architecture_summary TEXT, 
	expected_results TEXT, 
	results TEXT, 
	information_gaps TEXT, 
	status VARCHAR(40) NOT NULL, 
	outcome VARCHAR(40), 
	phase VARCHAR(60), 
	confidence VARCHAR(1) NOT NULL, 
	object_absence_reason VARCHAR(60), 
	object_absence_note TEXT, 
	announced_at DATE, 
	approved_at DATE, 
	funded_at DATE, 
	development_start_at DATE, 
	launch_planned_at DATE, 
	launch_actual_at DATE, 
	end_planned_at DATE, 
	end_actual_at DATE, 
	launch_planned_precision VARCHAR(20) NOT NULL, 
	launch_actual_precision VARCHAR(20) NOT NULL, 
	end_planned_precision VARCHAR(20) NOT NULL, 
	end_actual_precision VARCHAR(20) NOT NULL, 
	last_verified_at DATETIME, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	notes TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(programme_id) REFERENCES programmes (id), 
	FOREIGN KEY(lead_organisation_id) REFERENCES organisations (id), 
	FOREIGN KEY(destination_id) REFERENCES destinations (id)
);

-- object_missions
CREATE TABLE object_missions (
	id INTEGER NOT NULL, 
	object_id INTEGER NOT NULL, 
	mission_id INTEGER NOT NULL, 
	role VARCHAR(40) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (object_id, mission_id, role), 
	FOREIGN KEY(object_id) REFERENCES space_objects (id) ON DELETE CASCADE, 
	FOREIGN KEY(mission_id) REFERENCES missions (id) ON DELETE CASCADE
);

-- organisations
CREATE TABLE organisations (
	id INTEGER NOT NULL, 
	slug VARCHAR(160) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	name_fr VARCHAR(240), 
	acronym VARCHAR(40), 
	org_type VARCHAR(40) NOT NULL, 
	country_id INTEGER, 
	founded_year INTEGER, 
	website VARCHAR(400), 
	description TEXT, 
	parent_id INTEGER, 
	note TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(country_id) REFERENCES countries (id), 
	FOREIGN KEY(parent_id) REFERENCES organisations (id)
);

-- programmes
CREATE TABLE programmes (
	id INTEGER NOT NULL, 
	slug VARCHAR(160) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	name_fr VARCHAR(240), 
	organisation_id INTEGER, 
	category VARCHAR(80), 
	description TEXT, 
	status VARCHAR(40), 
	start_year INTEGER, 
	end_year INTEGER, 
	parent_id INTEGER, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(organisation_id) REFERENCES organisations (id), 
	FOREIGN KEY(parent_id) REFERENCES programmes (id)
);

-- source_snapshots
CREATE TABLE source_snapshots (
	id INTEGER NOT NULL, 
	source_id INTEGER, 
	url VARCHAR(600) NOT NULL, 
	fetched_at DATETIME NOT NULL, 
	http_status INTEGER, 
	sha256 VARCHAR(64) NOT NULL, 
	path VARCHAR(400), 
	byte_size INTEGER, 
	changed BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(source_id) REFERENCES sources (id)
);

-- sources
CREATE TABLE sources (
	id INTEGER NOT NULL, 
	slug VARCHAR(160) NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	organisation VARCHAR(200), 
	organisation_id INTEGER, 
	url VARCHAR(600) NOT NULL, 
	source_type VARCHAR(40) NOT NULL, 
	level VARCHAR(1) NOT NULL, 
	temporal_coverage VARCHAR(200), 
	access_method VARCHAR(200), 
	update_frequency VARCHAR(80), 
	reliability_note TEXT, 
	limitations TEXT, 
	last_checked_at DATETIME, 
	last_http_status INTEGER, 
	last_check_note TEXT, 
	is_active BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(organisation_id) REFERENCES organisations (id)
);

-- space_objects
CREATE TABLE space_objects (
	id INTEGER NOT NULL, 
	slug VARCHAR(200) NOT NULL, 
	name VARCHAR(240) NOT NULL, 
	object_type VARCHAR(40) NOT NULL, 
	cospar_id VARCHAR(40), 
	norad_id VARCHAR(20), 
	intl_designator VARCHAR(40), 
	launch_id INTEGER, 
	operator_organisation_id INTEGER, 
	manufacturer_organisation_id INTEGER, 
	mission_id INTEGER, 
	mass_kg FLOAT, 
	dimensions VARCHAR(200), 
	orbit_class VARCHAR(60), 
	orbit_details VARCHAR(240), 
	status VARCHAR(60), 
	launch_date DATE, 
	decay_date DATE, 
	confidence VARCHAR(1) NOT NULL, 
	notes TEXT, 
	last_verified_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(launch_id) REFERENCES launches (id), 
	FOREIGN KEY(operator_organisation_id) REFERENCES organisations (id), 
	FOREIGN KEY(manufacturer_organisation_id) REFERENCES organisations (id), 
	FOREIGN KEY(mission_id) REFERENCES missions (id)
);
