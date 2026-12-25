-- One row per trouble, from the night it was first seen until it is resolved.
create table incidents (
    id integer primary key,
    check_name text not null,
    is_critical integer not null check (is_critical in (0, 1)),
    owner text not null,
    runbook text not null,
    first_night text not null,
    last_night text not null,
    nights integer not null check (nights >= 1),
    failures integer not null,
    message text not null,
    sample text not null,
    -- The incident this one is a return of, when the same check failed again within two weeks.
    returned_after integer references incidents (id),
    resolved_night text,
    check (resolved_night is null or resolved_night >= first_night)
);

-- A check has at most one open incident.
create unique index incidents_one_open_per_check on incidents (check_name)
where resolved_night is null;

-- Who did what, and what they found.
create table incident_events (
    id integer primary key,
    incident_id integer not null references incidents (id),
    night text not null,
    kind text not null check (kind in ('opened', 'seen again', 'acknowledged', 'resolved')),
    who text not null,
    note text not null
);

create index incident_events_by_incident on incident_events (incident_id, id);
