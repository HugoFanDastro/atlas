# Architecture technique

## Principe directeur

Une seule source de vérité : la base relationnelle SQLite pilotée par SQLAlchemy.
L'interface web, Excel et CSV sont des **vues dérivées** ; aucune saisie ne s'y fait.
Chaque fait important est relié à une source par une ligne de `citations`.

## Couches

```
                 ┌──────────────────────────────────────────┐
   Sources       │ collecteurs (API, HTML, RSS)             │
   externes  ───►│  base.py : HTTP poli, snapshots, journal │
                 └───────────────┬──────────────────────────┘
                                 │ candidats / changements
                                 ▼
                 ┌──────────────────────────────────────────┐
                 │ candidates (file de validation)          │
                 │ change_log (ancienne → nouvelle valeur)  │
                 │ anomalies (priorité, statut)             │
                 └───────────────┬──────────────────────────┘
                                 │ décision humaine documentée
                                 ▼
   ┌──────────────────────────────────────────────────────────┐
   │ SQLite : missions, objets, lancements, événements,       │
   │ programmes, organisations, pays, destinations, sources,  │
   │ citations, historique de dates, alertes, couverture      │
   └───────┬───────────────┬───────────────┬──────────────────┘
           │               │               │
           ▼               ▼               ▼
      web Streamlit     Excel/CSV      Discord (rappels)
```

## Modules

| Module | Rôle |
| --- | --- |
| `atlas/models.py` | Schéma déclaratif SQLAlchemy, contraintes d'unicité |
| `atlas/db.py` | Moteur SQLite, `PRAGMA foreign_keys=ON`, WAL, session |
| `atlas/provenance.py` | Citations, journal de modifications, historique de dates, anomalies |
| `atlas/schemas.py` | Validation Pydantic (statuts, qualifications, périmètre 1957) |
| `atlas/repository.py` | lectures partagées par le web, Excel et CSV |
| `atlas/seed/` | **Non distribué** : jeu de démonstration privé, exclu pour droits de redistribution ; le code fonctionne sans lui (`--no-seed`) |
| `atlas/collectors/` | LL2 (API), chronologie NSSDCA (flux XML officiel), RSS, contrôle des sources |
| `atlas/audit/integrity.py` | 7 contrôles d'intégrité et de traçabilité |
| `atlas/audit/dedupe.py` | doublons potentiels, conflits COSPAR/NORAD |
| `atlas/audit/coverage.py` | couverture par décennie/agence/pays/catégorie + méthode |
| `atlas/alerts/reminders.py` | rappels J-90…H-1, anti-doublon, recalcul après report |
| `atlas/alerts/discord.py` | embeds, webhooks par salon, webhook par défaut, simulation locale |
| `atlas/quality.py` | verdicts de fiabilité (A–D), champs critiques, lecture seule |
| `atlas/exports/` | classeur 25 feuilles (dont 4 vues calendrier) et 14 CSV UTF-8 |
| `atlas/exports/calendar.py` | calendrier mensuel, vue annuelle, Gantt, agenda, filtres, feuille `Donnees` masquée |
| `atlas/backup.py` | sauvegarde cohérente, intégrité, restauration vérifiée |
| `web/app.py` | interface sombre type centre de contrôle |
| `scripts/` | `init_db.py` (schéma), `schema_doc.py` (documentation du schéma), `scan_public_tree.py` (contrôle de confidentialité) |

## Flux de collecte

1. Le collecteur interroge **une** cible par exécution, avec un User-Agent identifiable
   et un intervalle minimal.
2. Le contenu est enregistré dans `data/snapshots/` avec son empreinte SHA-256.
3. Chaque exécution écrit une ligne dans `collection_runs` : `succes`, `succes-avec-changements`,
   `partiel` ou `echec`, avec code HTTP, volume, erreur.
4. Les nouveautés deviennent des `candidates` — jamais des missions.
5. Les changements de date/statut deviennent des lignes `change_log` avec ancienne et nouvelle
   valeur, source et niveau de confiance ; l'application demande `--apply` et une revue humaine.
6. Toute ambiguïté produit une `anomaly` avec priorité et statut.

## Contraintes de fiabilité inscrites dans le code

- Périmètre : aucune date de lancement antérieure au 4 octobre 1957 (`schemas.MissionIn`).
- Statuts et qualifications fermés : une valeur inconnue est rejetée.
- Identifiants COSPAR/NORAD uniques contrôlés ; un identifiant incertain reste `NULL`.
- Aucune fusion de missions : seulement des signalements de doublons.
- Aucune suppression d'historique : `change_log` et `event_date_history` sont append-only.
- Un événement sans source primaire ne peut pas produire de notification.

## Exploitation

- Base locale : `data/atlas.db` (WAL). Sauvegardes dans `backups/` avec manifeste JSON.
- Planification : non fournie dans l'alpha publique ; le worker peut être lancé par Task Scheduler ou cron selon l'environnement.
- Mode Discord par défaut : simulation (`ATLAS_DISCORD_DRY_RUN=1`), écriture dans
  `data/discord_outbox/` ; l'envoi réel exige les webhooks en variables d'environnement.

## Évolutivité

- SQLAlchemy permet une migration PostgreSQL sans réécrire la logique métier
  (`ATLAS_DB_PATH` à remplacer par une URL de connexion via `atlas/db.py`).
- Les collecteurs sont indépendants et peuvent être exécutés séparément.
- Le schéma sépare déjà missions, objets, lancements et événements : l'ajout massif de données
  ne nécessite pas de refonte.
