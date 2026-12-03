# Modèle de données

Le schéma exhaustif des **30 tables** (colonnes, clés primaires, clés étrangères,
contraintes d'unicité, index) est généré depuis le schéma du code Atlas :
[`docs/SCHEMA.md`](SCHEMA.md) et [`docs/schema.sql`](schema.sql).
Relancer `python scripts/schema_doc.py` après toute évolution du modèle.

## Les quatre notions séparées

| Notion | Table | Exemple |
| --- | --- | --- |
| Mission (intention, programme d'activité) | `missions` | Apollo 11, Rosetta |
| Objet spatial (corps physique) | `space_objects` | Columbia (CSM-107), Philae |
| Lancement (tir d'un lanceur) | `launches` | Saturn V SA-504 |
| Événement (étape datée) | `events` | Alunissage du 20/07/1969 |

Relations : un lancement peut emporter plusieurs objets ; une mission peut mobiliser plusieurs
objets ; un objet peut servir plusieurs missions (`object_missions`, rôle explicite).
Une mission peut avoir plusieurs événements, sans limite arbitraire.
Aucune clé étrangère ne force une mission à avoir un objet : l'absence est une **lacune signalée**.

Une mission sans date de lancement reste une mission à part entière : `launch_actual_at`
et `launch_planned_at` peuvent rester nuls. Elle est alors absente du calendrier, mais
présente au catalogue, dans la fiche web et dans le bloc « sans date » du Gantt. Aucune
date n'est déduite ou inventée pour la placer.

### Statuts, annulation et échec

`missions.status` porte l'état courant ; `mission_status_history` conserve chaque
transition avec son ancien statut, le nouveau, la date, la raison documentée et la source.
Une **annulation** (`annulee`, `abandonnee`) est donc distincte d'un **échec après
lancement** (`echec`, `echec-partiel`) : les deux restent des lignes d'historique, même
si le statut courant évolue ensuite. Les objectifs initiaux (`objectives_primary`) et
les dates d'annonce (`announced_at`) sont conservés sur la mission.

`mission_launch_date_history` conserve les dates d'annonce initiale, prévisionnelles et
les reports (`date_kind` : `annonce-initiale`, `previsionnelle`, `report`, `date-reelle`).
Chaque ligne porte aussi la précision (`heure`, `jour`, `mois`, `annee`) et le statut
(`previsionnelle`, `confirmee`, `realisee`). Une nouvelle valeur marque l'ancienne `superseded_at` au lieu
de l'écraser. Chaque ligne porte sa source, la date de publication de celle-ci et son
niveau de confiance. `mission_phases` conserve les phases datées (conception,
développement, préparation, lancement, opérations) lorsqu'elles sont documentées ; le
Gantt n'affiche que les phases réellement présentes.

Une mission sans objet spatial porte un motif explicite (`object_absence_reason`) :
annulation avant/après construction, matériel réaffecté, mission jamais arrivée au
lancement, objet non identifié ou motif non documenté. L'absence est une information,
jamais une erreur bloquante. Voir `POLITIQUE_OBJETS.md`.

## Tables principales

### Référentiels
- `countries` — pays, y compris États historiques (URSS, `is_current = 0`).
- `organisations` — agences, entreprises, laboratoires, universités, registres ; description et site officiel.
- `destinations` — corps célestes, orbites, régions.
- `programmes` — programmes parents, avec organisation porteuse.

### Catalogues
- `missions` — nom, nom officiel, acronyme, alias JSON, programme, agence principale,
  destination, catégorie/sous-catégorie/type, description, objectifs initiaux,
  questions scientifiques, opérations, architecture, résultats attendus/obtenus,
  lacunes documentaires, statut, issue, phase, confiance, jalons de projet,
  dates de lancement/fin prévues et réelles, vérification.
- `mission_objectives` — objectif, type, étape (`initial`, `revise`, `atteint`), source,
  confiance et note. Un objectif initial n'est jamais présenté comme un résultat.
- `instruments` — nom, acronyme, type, principe, paramètre mesuré, objectif scientifique,
  statut, source primaire, confiance, `component_class` (neuf classes : instrument
  scientifique, ensemble
  d'expériences, charge utile, sous-système, équipement, plateforme, véhicule spatial,
  système de déploiement, démonstrateur) et `parent_id` (hiérarchie EASEP, PEN, etc.).
- `mission_instruments` — instrument ↔ mission ↔ plateforme, avec rôle et note.
- `instrument_organisations` — développement, fourniture ou financement d'un instrument.
- `external_links` — lien polymorphe (mission, programme, organisation, instrument, objet),
  URL, titre, type, éditeur, caractère officiel, date de vérification, code HTTP,
  résultat, pertinence, URL finale, type de contenu, source.
- `external_link_checks` — historique append-only des contrôles HTTP : date, code,
  résultat, pertinence, URL finale, type de contenu, note. Un lien peut avoir plusieurs
  contrôles ; le dernier état est repris dans `external_links`.
- `space_objects` — nom, type, COSPAR, NORAD, désignation internationale, lancement,
  opérateur, constructeur, mission, masse, dimensions, orbite, statut orbital,
  dates de lancement et de désintégration, confiance.
- `launches` — désignation, nom, identifiant externe, opérateur, mission, lanceur,
  famille, site, pas de tir, date UTC, précision et qualification, fenêtre, statut,
  **type de tir** (`tir-orbital`, `essai-au-sol`, `autre-preparatoire`). Un essai au sol
  n'est jamais compté comme un lancement effectif.
- `events` — type, nom, description, importance, date initiale, date prévisionnelle
  courante, date réelle UTC, fuseau, précision, qualification, confirmation,
  source primaire, dates de publication/collecte/vérification.
- `event_date_history` — ancienne valeur, nouvelle valeur, date de détection, source,
  confiance, motif. **Aucune date n'est écrasée sans laisser de trace.**
- `mission_status_history` — ancien/nouveau statut, date, raison, source, confiance.
- `mission_launch_date_history` — dates d'annonce/prévision/report/date réelle, précision,
  statut, source, publication, confiance, motif, date de remplacement (`superseded_at`).
- `mission_phases` — phase, début, fin, source, note ; aucune phase sans date n'est
  placée sur le Gantt.

### Traçabilité et qualité
- `sources` — titre, organisme, URL, type, niveau A–D, couverture, accès, fréquence,
  fiabilité, limites, dernier contrôle HTTP, note d'état.
- `citations` — (`entity_type`, `entity_id`, `field_name`) → source, note, confiance.
  Unicité par (entité, champ, source) : on peut citer le même fait par deux sources.
- `change_log` — journal append-only des modifications, avec revue humaine.
- `anomalies` — type, priorité, entité, preuve, statut, dernière analyse, statut de
  réexamen (`distinct_confirme`, `doublon_confirme`, `neutralise_par_regle`,
  `a_reexaminer`), méthode, auteur, date, justification et preuves JSON.
- `anomaly_reviews` — historique append-only des réexamens : ancien statut, nouveau
  statut, ancienne et nouvelle justification, méthode, preuves, auteur, date.
- `candidates` — file de validation des nouveautés détectées.
- `collection_runs` — journal d'exécution des collectes (échec ≠ absence de changement).
- `source_snapshots` — empreinte SHA-256 et chemin du contenu collecté.
- `alerts` — rappels planifiés, clé de déduplication, statut, erreur.
- `coverage_snapshots` — indicateurs de couverture figés avec leur méthode.

## Invariants vérifiés par l'audit

1. Unicité des slugs ; unicité COSPAR/NORAD par objet.
2. Intégrité des clés étrangères (`PRAGMA foreign_key_check`).
3. Chaque mission, objet et lancement possède au moins une citation ; chaque événement
   une source primaire.
4. Aucune date antérieure au 04/10/1957 ; fin ≥ lancement ; désintégration ≥ lancement.
5. Un objet relié à un lancement ; les objets non reliés sont listés, pas supprimés.
6. La dernière entrée d'historique de date correspond à la valeur courante, sinon une
   modification a contourné la traçabilité et une anomalie est créée.
7. Les identifiants manquants sont comptés comme lacunes (`severity = info`), jamais inventés.
8. Chaque objectif et instrument possède une source ; chaque instrument est relié à une
   mission ; les types et statuts appartiennent aux codes fermés.
9. Chaque lien possède une URL http(s), un titre, un éditeur et un type d'entité valide ;
   un lien officiel doit avoir une source.
10. Une mission future ou annulée peut avoir un inventaire vide : l'absence est affichée,
    jamais comblée par analogie.
11. Tout enregistrement de tir porte un `launch_type` valide ; un essai au sol ne porte
    jamais de date de lancement effectif au niveau de la mission.

## Conventions

- Tous les instants sont stockés en UTC, sans fuseau (`DATETIME` naïf) : le fuseau et la
  précision sont des champs séparés.
- Dates seules (`DATE`) pour les jalons sans heure connue.
- Codes fermés : statuts de mission, qualifications de date, types d'objets, niveaux de source.
- Les alias sont un tableau JSON (`aliases_json`) pour la recherche et le rapprochement.

## Migration PostgreSQL

Le schéma n'utilise aucune spécificité SQLite hors `PRAGMA` (activés dans `atlas/db.py`).
Étapes : créer un moteur PostgreSQL, remplacer `create_db_engine`, exécuter
`Base.metadata.create_all`, migrer les données via `pandas.to_sql` ou `pgloader`,
puis rejouer les contrôles d'intégrité. Aucune décision de migration n'est prise à ce stade.
