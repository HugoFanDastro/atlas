"""Coeur d'application des plans Atlas, partagé par les tests et l'executeur.

Ce module reprend le coeur de ``tester_plans_prod20.apply``. Une seule
implémentation applique les plans, sur copie comme sur une cible autorisée.
L'appelant possède la transaction avec ``atomic=True`` et peut tracer
``applied_by``.

PROD28 : les dates de capture/consultation ne sont plus prises dans une
constante calculée à l'import. Elles viennent de l'opération ou du plan, et
restent explicitement inconnues (``date_inconnue``) lorsque le plan ne les
documente pas. Les identités réutilisées (slug/COSPAR) et les relations
préexistantes sont contrôlées avant tout écrasement.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone

DATE_INCONNUE = "date_inconnue"


def _registration_now(now: str | None = None) -> str:
    """Date d'enregistrement réelle de l'exécution, jamais une date de capture."""
    return now or datetime.now(timezone.utc).replace(microsecond=0).isoformat(sep=" ")


def _documented_date(plan: dict, op: dict, field: str) -> str:
    """Date documentée par l'opération ou le plan ; inconnue sinon.

    On ne remplace jamais une date de capture ou de consultation absente par
    l'heure de l'exécution. Le schéma Atlas impose seulement ``NOT NULL`` sur
    ces colonnes TEXT : ``date_inconnue`` conserve donc l'information sans
    migration et sans fabriquer une date.
    """
    value = op.get(field)
    if value is None:
        value = plan.get(field)
    if value is None:
        return DATE_INCONNUE
    return str(value)


def source_id_for(connection: sqlite3.Connection, key: str, created: dict[str, int]) -> int:
    if key in created:
        return created[key]
    slug = {"celestrak": "celestrak", "nasa-planetary-chronology": "nasa-planetary-chronology"}.get(key, key)
    row = connection.execute("select id from sources where slug=?", (slug,)).fetchone()
    if row is None:
        raise RuntimeError(f"source absente : {key}")
    return int(row[0])


def entity_id_for(connection: sqlite3.Connection, key: str, ids: dict[str, int]) -> int:
    if key in ids:
        return ids[key]
    kind, _, code = key.partition(":")
    if kind == "mission":
        row = connection.execute("select id from missions where slug=?", (code,)).fetchone()
    elif kind == "object":
        row = connection.execute("select id from space_objects where slug=?", (code + "-objet",)).fetchone()
    elif kind == "launch":
        row = connection.execute("select id from launches where slug=?", ("lancement-" + code,)).fetchone()
    else:
        row = None
    if row is None:
        raise RuntimeError(f"entité absente : {key}")
    ids[key] = int(row[0])
    return int(row[0])


def _same_text(left: object, right: object) -> bool:
    return (None if left is None else str(left)) == (None if right is None else str(right))


def _reuse_mission(connection: sqlite3.Connection, values: dict) -> int | None:
    row = connection.execute(
        "select id,name,official_name from missions where slug=?", (values["slug"],)
    ).fetchone()
    if row is None:
        return None
    if not _same_text(row[1], values.get("name")):
        raise RuntimeError(
            f"collision de mission : slug {values['slug']!r} déjà porté par {row[1]!r}, "
            f"nom proposé {values.get('name')!r}"
        )
    if values.get("official_name") is not None and not _same_text(row[2], values.get("official_name")):
        raise RuntimeError(
            f"collision de mission : official_name incompatible pour {values['slug']!r}"
        )
    return int(row[0])


def _reuse_launch(connection: sqlite3.Connection, values: dict) -> int | None:
    row = connection.execute(
        "select id,name,designator from launches where slug=?", (values["slug"],)
    ).fetchone()
    if row is None:
        return None
    if not _same_text(row[1], values.get("name")):
        raise RuntimeError(
            f"collision de lancement : slug {values['slug']!r} déjà porté par {row[1]!r}, "
            f"nom proposé {values.get('name')!r}"
        )
    if values.get("designator") is not None and not _same_text(row[2], values.get("designator")):
        raise RuntimeError(
            f"collision de lancement : designator incompatible pour {values['slug']!r}"
        )
    return int(row[0])


def _reuse_object(connection: sqlite3.Connection, values: dict) -> int | None:
    """Réutilise uniquement une identité strictement identique.

    Un COSPAR déjà porté par un autre slug est une collision ambiguë : on ne
    choisit pas silencieusement l'un des deux objets. De même, un slug existant
    dont le COSPAR ou le nom diffère n'est pas une simple répétition idempotente.
    """
    cospar = values.get("cospar_id")
    rows = connection.execute(
        "select id,slug,name,cospar_id from space_objects where slug=? or (cospar_id is not null and cospar_id=?)",
        (values["slug"], cospar),
    ).fetchall()
    if not rows:
        return None
    if len(rows) > 1:
        raise RuntimeError(
            f"identité d'objet ambiguë pour {values['slug']!r}/{cospar!r} : "
            f"{[(row[1], row[3]) for row in rows]}"
        )
    row = rows[0]
    if row[1] != values["slug"]:
        raise RuntimeError(
            f"collision COSPAR : {cospar!r} déjà porté par le slug {row[1]!r}, "
            f"slug proposé {values['slug']!r}"
        )
    if not _same_text(row[2], values.get("name")):
        raise RuntimeError(
            f"collision d'objet : slug {values['slug']!r} déjà porté par {row[2]!r}, "
            f"nom proposé {values.get('name')!r}"
        )
    if not _same_text(row[3], cospar):
        raise RuntimeError(
            f"collision d'objet : COSPAR existant {row[3]!r} incompatible avec {cospar!r} "
            f"pour {values['slug']!r}"
        )
    return int(row[0])


def _reuse_source(connection: sqlite3.Connection, values: dict) -> int | None:
    row = connection.execute(
        "select id,title,url from sources where slug=?", (values["slug"],)
    ).fetchone()
    if row is None:
        return None
    if not _same_text(row[1], values.get("title")) or not _same_text(row[2], values.get("url")):
        raise RuntimeError(
            f"collision de source : slug {values['slug']!r} avec un titre ou une URL différent"
        )
    return int(row[0])


def insert_citation(
    connection: sqlite3.Connection,
    plan: dict,
    op: dict,
    ids: dict[str, int],
    created_sources: dict[str, int],
) -> bool:
    entity_key = op.get("entity_key")
    if entity_key:
        entity_type, entity_id = {
            "mission": ("mission", entity_id_for(connection, entity_key, ids)),
            "object": ("space_object", entity_id_for(connection, entity_key, ids)),
            "launch": ("launch", entity_id_for(connection, entity_key, ids)),
        }[entity_key.split(":", 1)[0]]
    else:
        entity_type = op["entity_type"]
        entity_id = int(op["entity_id"])
    source_id = source_id_for(connection, op["source_key"], created_sources)
    exists = connection.execute(
        "select 1 from citations where entity_type=? and entity_id=? and field_name=? and source_id=?",
        (entity_type, entity_id, op["field_name"], source_id),
    ).fetchone()
    if exists:
        return False
    connection.execute(
        "insert into citations(entity_type,entity_id,field_name,source_id,note,confidence,retrieved_at) values(?,?,?,?,?,?,?)",
        (
            entity_type,
            entity_id,
            op["field_name"],
            source_id,
            op.get("note"),
            op.get("confidence", "B"),
            _documented_date(plan, op, "retrieved_at"),
        ),
    )
    return True


def insert_log(
    connection: sqlite3.Connection,
    plan: dict,
    op: dict,
    ids: dict[str, int],
    applied_by: str = "prod20-test-copie",
    now: str | None = None,
) -> bool:
    entity_key = op["entity_key"]
    kind, _, _ = entity_key.partition(":")
    entity_type = {"mission": "mission", "object": "space_object", "launch": "launch"}[kind]
    entity_id = entity_id_for(connection, entity_key, ids)
    note = op.get("note", "")
    exists = connection.execute(
        "select 1 from change_log where entity_type=? and entity_id=? and field_name=? and change_type=? and note=?",
        (entity_type, entity_id, op["field_name"], op["change_type"], note),
    ).fetchone()
    if exists:
        return False
    detected_at = op.get("detected_at") or now or _registration_now()
    connection.execute(
        "insert into change_log(entity_type,entity_id,field_name,old_value,new_value,change_type,detected_at,source_id,confidence,applied_by,review_status,note) "
        "values(?,?,?,?,?,?,?,?,?,?,?,?)",
        (entity_type, entity_id, op["field_name"], None, op.get("new_value"), op["change_type"], detected_at, None, "B", applied_by, "validee", note),
    )
    return True


def apply(
    connection: sqlite3.Connection,
    plan: dict,
    fail_after: int | None = None,
    atomic: bool = False,
    applied_by: str = "prod20-test-copie",
    now: str | None = None,
) -> dict:
    """Applique les opérations admissibles.

    Par défaut, ouvre et valide sa propre transaction. Avec ``atomic=True``,
    le caller possède la transaction : aucune ouverture, validation ou
    annulation n'est faite ici.
    """
    ids: dict[str, int] = {}
    created_sources: dict[str, int] = {}
    stats = Counter()
    processed = 0
    run_now = _registration_now(now)
    if not atomic:
        connection.execute("BEGIN")
    try:
        # Les preuves communes sont enregistrées avant les opérations.
        snapshot_registration = plan.get("snapshot_registration")
        if snapshot_registration:
            source_id = int(snapshot_registration["source_id"])
            exists = connection.execute(
                "select 1 from source_snapshots where source_id=? and sha256=? and path=?",
                (source_id, snapshot_registration["sha256"], snapshot_registration["path"]),
            ).fetchone()
            if not exists:
                connection.execute(
                    "insert into source_snapshots(source_id,url,fetched_at,http_status,sha256,path,byte_size,changed) values(?,?,?,?,?,?,?,?)",
                    (
                        source_id,
                        snapshot_registration["url"],
                        snapshot_registration.get("fetched_at") or _documented_date(plan, {}, "fetched_at"),
                        200,
                        snapshot_registration["sha256"],
                        snapshot_registration["path"],
                        snapshot_registration["byte_size"],
                        0,
                    ),
                )
                stats["snapshots"] += 1
        for op in plan["operations"]:
            if op.get("status") != "admissible":
                stats["refusees"] += 1
                continue
            processed += 1
            kind = op["kind"]
            changed = False
            if kind in {"set_space_object_field", "correct_space_object_field"}:
                current = connection.execute(
                    f'select "{op["field_name"]}" from space_objects where id=?',
                    (int(op["entity_id"]),),
                ).fetchone()
                if current is None:
                    raise RuntimeError(f"objet absent : {op['operation_id']}")
                current_value = current[0]
                if str(current_value) == str(op["proposed_value"]):
                    stats["skipped"] += 1
                else:
                    expected = op.get("expected_current_value")
                    if expected is not None and str(current_value) != str(expected):
                        raise RuntimeError(f"précondition courante fausse : {op['operation_id']}")
                    if current_value not in (None, "") and op.get("change_type") != "correction":
                        raise RuntimeError(f"écrasement refusé : {op['operation_id']}")
                    connection.execute(
                        f'update space_objects set "{op["field_name"]}"=? where id=?',
                        (str(op["proposed_value"]), int(op["entity_id"])),
                    )
                    changed = True
                    stats["fields"] += 1
                evidence = (op.get("evidence") or [{}])[0]
                source_id = evidence.get("source_id")
                if source_id is not None:
                    exists = connection.execute(
                        "select 1 from citations where entity_type='space_object' and entity_id=? and field_name=? and source_id=?",
                        (int(op["entity_id"]), op["field_name"], int(source_id)),
                    ).fetchone()
                    if not exists:
                        connection.execute(
                            "insert into citations(entity_type,entity_id,field_name,source_id,note,confidence,retrieved_at) values(?,?,?,?,?,?,?)",
                            (
                                "space_object",
                                int(op["entity_id"]),
                                op["field_name"],
                                int(source_id),
                                evidence.get("quote"),
                                op.get("confidence", "B"),
                                _documented_date(plan, op, "retrieved_at"),
                            ),
                        )
                        stats["citations"] += 1
                if changed:
                    connection.execute(
                        "insert into change_log(entity_type,entity_id,field_name,old_value,new_value,change_type,detected_at,source_id,confidence,applied_by,review_status,note) "
                        "values(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            "space_object",
                            int(op["entity_id"]),
                            op["field_name"],
                            None if current_value is None else str(current_value),
                            str(op["proposed_value"]),
                            "integration_proposee",
                            op.get("detected_at") or run_now,
                            int(source_id) if source_id else None,
                            op.get("confidence", "B"),
                            applied_by,
                            "validee",
                            f"operation_id={op['operation_id']}",
                        ),
                    )
                    stats["logs"] += 1
            elif kind == "set_mission_aliases":
                current = connection.execute("select aliases_json from missions where id=?", (int(op["entity_id"]),)).fetchone()
                if current is None:
                    raise RuntimeError(f"mission absente : {op['operation_id']}")
                current_list = json.loads(current[0] or "[]")
                if current_list == op["proposed_value"]:
                    stats["skipped"] += 1
                else:
                    if current_list != op["expected_current_value"]:
                        raise RuntimeError(f"précondition alias fausse : {op['operation_id']}")
                    connection.execute(
                        "update missions set aliases_json=? where id=?",
                        (json.dumps(op["proposed_value"], ensure_ascii=False), int(op["entity_id"])),
                    )
                    changed = True
                    stats["fields"] += 1
                evidence = (op.get("evidence") or [{}])[0]
                source_id = evidence.get("source_id")
                exists = connection.execute(
                    "select 1 from citations where entity_type='mission' and entity_id=? and field_name='aliases_json' and source_id=?",
                    (int(op["entity_id"]), int(source_id)),
                ).fetchone()
                if source_id is not None and not exists:
                    connection.execute(
                        "insert into citations(entity_type,entity_id,field_name,source_id,note,confidence,retrieved_at) values(?,?,?,?,?,?,?)",
                        (
                            "mission",
                            int(op["entity_id"]),
                            "aliases_json",
                            int(source_id),
                            evidence.get("quote"),
                            op.get("confidence", "A"),
                            _documented_date(plan, op, "retrieved_at"),
                        ),
                    )
                    stats["citations"] += 1
                if changed:
                    connection.execute(
                        "insert into change_log(entity_type,entity_id,field_name,old_value,new_value,change_type,detected_at,source_id,confidence,applied_by,review_status,note) "
                        "values(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            "mission",
                            int(op["entity_id"]),
                            "aliases_json",
                            json.dumps(current_list, ensure_ascii=False),
                            json.dumps(op["proposed_value"], ensure_ascii=False),
                            "alias",
                            op.get("detected_at") or run_now,
                            int(source_id) if source_id else None,
                            op.get("confidence", "A"),
                            applied_by,
                            "validee",
                            f"operation_id={op['operation_id']}",
                        ),
                    )
                    stats["logs"] += 1
            elif kind == "create_source":
                values = op["values"]
                row_id = _reuse_source(connection, values)
                if row_id is not None:
                    created_sources[op["key"]] = row_id
                    stats["skipped"] += 1
                else:
                    cursor = connection.execute(
                        "insert into sources(slug,title,organisation,url,source_type,level,temporal_coverage,access_method,update_frequency,reliability_note,limitations,last_checked_at,last_http_status,last_check_note,is_active) "
                        "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            values["slug"],
                            values["title"],
                            values.get("organisation"),
                            values["url"],
                            values.get("source_type", "html"),
                            values.get("level", "C"),
                            values.get("temporal_coverage"),
                            values.get("access_method"),
                            values.get("update_frequency"),
                            values.get("reliability_note"),
                            values.get("limitations"),
                            None,
                            None,
                            None,
                            int(values.get("is_active", True)),
                        ),
                    )
                    created_sources[op["key"]] = int(cursor.lastrowid)
                    stats["sources"] += 1
            elif kind == "create_source_snapshot":
                source_key = op.get("source_slug") or op.get("source_key")
                source_id = source_id_for(connection, source_key, created_sources)
                exists = connection.execute(
                    "select 1 from source_snapshots where source_id=? and sha256=? and path=?",
                    (source_id, op["sha256"], op["path"]),
                ).fetchone()
                if exists:
                    stats["skipped"] += 1
                else:
                    connection.execute(
                        "insert into source_snapshots(source_id,url,fetched_at,http_status,sha256,path,byte_size,changed) values(?,?,?,?,?,?,?,?)",
                        (
                            source_id,
                            op["url"],
                            op.get("fetched_at") or _documented_date(plan, op, "fetched_at"),
                            op.get("http_status", 200),
                            op["sha256"],
                            op["path"],
                            op["byte_size"],
                            0,
                        ),
                    )
                    stats["snapshots"] += 1
            elif kind == "create_mission":
                values = op["values"]
                row_id = _reuse_mission(connection, values)
                if row_id is not None:
                    ids[op["key"]] = row_id
                    stats["skipped"] += 1
                else:
                    aliases = values.get("aliases_json")
                    if isinstance(aliases, (list, dict)):
                        aliases = json.dumps(aliases, ensure_ascii=False)
                    cursor = connection.execute(
                        "insert into missions(slug,name,official_name,aliases_json,category,mission_type,description,status,outcome,confidence,launch_actual_at,launch_actual_precision,information_gaps,notes,created_at,updated_at) "
                        "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            values["slug"],
                            values["name"],
                            values.get("official_name"),
                            aliases,
                            values.get("category"),
                            values.get("mission_type"),
                            values.get("description"),
                            values["status"],
                            values.get("outcome"),
                            values.get("confidence", "B"),
                            values.get("launch_actual_at"),
                            values.get("launch_actual_precision", "jour"),
                            values.get("information_gaps"),
                            values.get("notes"),
                            values.get("created_at") or run_now,
                            values.get("updated_at") or run_now,
                        ),
                    )
                    ids[op["key"]] = int(cursor.lastrowid)
                    stats["missions"] += 1
            elif kind == "create_launch":
                values = op["values"]
                row_id = _reuse_launch(connection, values)
                if row_id is not None:
                    ids[op["key"]] = row_id
                    stats["skipped"] += 1
                else:
                    cursor = connection.execute(
                        "insert into launches(slug,name,designator,provider_organisation_id,mission_id,vehicle,vehicle_family,pad,site,site_country_id,launch_datetime_utc,date_precision,date_qualifier,window_start_utc,window_end_utc,status,outcome,confidence,notes,last_verified_at,launch_type) "
                        "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            values["slug"],
                            values["name"],
                            values.get("designator"),
                            None,
                            None,
                            values.get("vehicle"),
                            None,
                            None,
                            values.get("site"),
                            None,
                            values.get("launch_datetime_utc"),
                            values.get("date_precision", "jour"),
                            values.get("date_qualifier", "historique-verifiee"),
                            None,
                            None,
                            values.get("status"),
                            values.get("outcome"),
                            values.get("confidence", "B"),
                            values.get("notes"),
                            None,
                            values.get("launch_type", "tir-orbital"),
                        ),
                    )
                    ids[op["key"]] = int(cursor.lastrowid)
                    stats["launches"] += 1
            elif kind == "create_space_object":
                values = op["values"]
                row_id = _reuse_object(connection, values)
                if row_id is not None:
                    ids[op["key"]] = row_id
                    stats["skipped"] += 1
                else:
                    cursor = connection.execute(
                        "insert into space_objects(slug,name,object_type,cospar_id,norad_id,intl_designator,launch_id,operator_organisation_id,manufacturer_organisation_id,mission_id,mass_kg,dimensions,orbit_class,orbit_details,status,launch_date,decay_date,confidence,notes,last_verified_at) "
                        "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            values["slug"],
                            values["name"],
                            values["object_type"],
                            values.get("cospar_id"),
                            values.get("norad_id"),
                            None,
                            None,
                            None,
                            None,
                            None,
                            None,
                            None,
                            None,
                            None,
                            values.get("status"),
                            values.get("launch_date"),
                            values.get("decay_date"),
                            values.get("confidence", "B"),
                            values.get("notes"),
                            None,
                        ),
                    )
                    ids[op["key"]] = int(cursor.lastrowid)
                    stats["objects"] += 1
            elif kind == "create_object_mission":
                object_id = entity_id_for(connection, op["object_key"], ids)
                mission_id = entity_id_for(connection, op["mission_key"], ids)
                launch_id = entity_id_for(connection, op["launch_key"], ids)
                object_row = connection.execute(
                    "select launch_id,mission_id from space_objects where id=?", (object_id,)
                ).fetchone()
                if object_row is None:
                    raise RuntimeError(f"objet absent pour la relation : {op['operation_id']}")
                if object_row[0] is not None and int(object_row[0]) != launch_id:
                    raise RuntimeError(
                        f"relation incompatible : objet {object_id} déjà lié au lancement {object_row[0]}, "
                        f"relation proposée {launch_id}"
                    )
                if object_row[1] is not None and int(object_row[1]) != mission_id:
                    raise RuntimeError(
                        f"relation incompatible : objet {object_id} déjà lié à la mission {object_row[1]}, "
                        f"relation proposée {mission_id}"
                    )
                launch_row = connection.execute(
                    "select mission_id from launches where id=?", (launch_id,)
                ).fetchone()
                if launch_row is None:
                    raise RuntimeError(f"lancement absent pour la relation : {op['operation_id']}")
                if launch_row[0] is not None and int(launch_row[0]) != mission_id:
                    raise RuntimeError(
                        f"relation incompatible : lancement {launch_id} déjà lié à la mission {launch_row[0]}, "
                        f"relation proposée {mission_id}"
                    )
                exists = connection.execute(
                    "select 1 from object_missions where object_id=? and mission_id=? and role=?",
                    (object_id, mission_id, op["role"]),
                ).fetchone()
                if exists:
                    stats["skipped"] += 1
                else:
                    connection.execute(
                        "insert into object_missions(object_id,mission_id,role) values(?,?,?)",
                        (object_id, mission_id, op["role"]),
                    )
                    stats["links"] += 1
                connection.execute(
                    "update space_objects set launch_id=?, mission_id=? where id=?",
                    (launch_id, mission_id, object_id),
                )
                connection.execute("update launches set mission_id=? where id=?", (mission_id, launch_id))
            elif kind == "create_citation":
                if insert_citation(connection, plan, op, ids, created_sources):
                    stats["citations"] += 1
                else:
                    stats["skipped"] += 1
            elif kind == "create_change_log":
                if insert_log(connection, plan, op, ids, applied_by, run_now):
                    stats["logs"] += 1
                else:
                    stats["skipped"] += 1
            else:
                raise RuntimeError(f"type d'opération inconnu : {kind}")
            if fail_after is not None and processed >= fail_after:
                raise RuntimeError("interruption simulée pendant l'intégration")
        if not atomic:
            connection.commit()
    except Exception:
        if not atomic:
            connection.rollback()
        raise
    return dict(stats)
