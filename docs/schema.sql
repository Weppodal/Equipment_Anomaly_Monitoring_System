-- Схема базы данных PostgreSQL для системы мониторинга аномалий оборудования

CREATE TABLE analyzing_methods (
	id INTEGER NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);

CREATE INDEX ix_analyzing_methods_id ON analyzing_methods (id);

CREATE TABLE parameters (
	id INTEGER NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);

CREATE INDEX ix_parameters_id ON parameters (id);

CREATE TABLE reviews (
	id INTEGER NOT NULL, 
	name VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);

CREATE INDEX ix_reviews_id ON reviews (id);

CREATE TABLE user_roles (
	id INTEGER NOT NULL, 
	name VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (name)
);

CREATE INDEX ix_user_roles_id ON user_roles (id);

CREATE TABLE users (
	id INTEGER NOT NULL, 
	username VARCHAR(64) NOT NULL, 
	role_id INTEGER NOT NULL, 
	password_hash VARCHAR(256) NOT NULL, 
	created_date DATE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (username), 
	FOREIGN KEY(role_id) REFERENCES user_roles (id)
);

CREATE INDEX ix_users_id ON users (id);

CREATE TABLE audit_log (
	id INTEGER NOT NULL, 
	user_id INTEGER, 
	action VARCHAR(128) NOT NULL, 
	details TEXT, 
	time DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
);

CREATE INDEX ix_audit_log_id ON audit_log (id);

CREATE TABLE telemetry_files (
	id INTEGER NOT NULL, 
	filename VARCHAR(255) NOT NULL, 
	device_id VARCHAR(64) NOT NULL, 
	row_count INTEGER NOT NULL, 
	start_time DATETIME NOT NULL, 
	end_time DATETIME NOT NULL, 
	uploader_id INTEGER, 
	upload_datetime DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(uploader_id) REFERENCES users (id)
);

CREATE INDEX ix_telemetry_files_id ON telemetry_files (id);

CREATE TABLE processing_jobs (
	id INTEGER NOT NULL, 
	file_id INTEGER NOT NULL, 
	method_id INTEGER NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	error_code VARCHAR(32), 
	created_datetime DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(file_id) REFERENCES telemetry_files (id) ON DELETE CASCADE, 
	FOREIGN KEY(method_id) REFERENCES analyzing_methods (id) ON DELETE CASCADE
);

CREATE INDEX ix_processing_jobs_id ON processing_jobs (id);

CREATE TABLE telemetry_series (
	id INTEGER NOT NULL, 
	file_id INTEGER NOT NULL, 
	timestamp DATETIME NOT NULL, 
	temperature DOUBLE NOT NULL, 
	vibration DOUBLE NOT NULL, 
	current DOUBLE NOT NULL, 
	pressure DOUBLE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(file_id) REFERENCES telemetry_files (id) ON DELETE CASCADE
);

CREATE INDEX ix_telemetry_series_id ON telemetry_series (id);

CREATE INDEX ix_telemetry_series_file_ts ON telemetry_series (file_id, timestamp);

CREATE TABLE anomaly_events (
	id INTEGER NOT NULL, 
	job_id INTEGER NOT NULL, 
	local_event_id INTEGER NOT NULL, 
	parameter_id INTEGER NOT NULL, 
	start_time DATETIME NOT NULL, 
	end_time DATETIME NOT NULL, 
	peak_value DOUBLE NOT NULL, 
	deviation DOUBLE NOT NULL, 
	review_id INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(job_id) REFERENCES processing_jobs (id) ON DELETE CASCADE, 
	FOREIGN KEY(parameter_id) REFERENCES parameters (id) ON DELETE CASCADE, 
	FOREIGN KEY(review_id) REFERENCES reviews (id)
);

CREATE INDEX ix_anomaly_events_id ON anomaly_events (id);
