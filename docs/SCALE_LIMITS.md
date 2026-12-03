# Limites d'échelle et capacités réelles

Ce document chiffre ce que la chaîne actuelle supporte, ce qu'elle ne supporte
pas confortablement, et à partir de quand il faudra changer d'architecture.
Aucun chiffre n'est extrapolé sans être signalé comme tel.

## Mesures réelles de génération Excel

Mesures réalisées avec un banc d'export interne (non distribué) : base SQLite
temporaire, N événements synthétiques, une mission, 25 feuilles, mesure du temps
complet d'export et de la taille du fichier. Résultats du 22/11/2026
(Windows, Python 3.11.9, openpyxl 3.1.5) :

| Événements | Temps d'export | Taille `.xlsx` | Temps par événement |
| ---: | ---: | ---: | ---: |
| 2 000 | 2,68 s | 0,38 Mo | 1,3 ms |
| 5 000 | 6,39 s | 0,87 Mo | 1,3 ms |
| 20 000 | 22,01 s | 3,43 Mo | 1,1 ms |

La croissance est **linéaire** sur ce domaine. Extrapolation (non mesurée) :
50 000 événements ≈ 55 s et 8,5 Mo ; 100 000 ≈ 110 s et 17 Mo, avec un pic
mémoire openpyxl qui devient le facteur limitant (le classeur est construit
entièrement en mémoire avant écriture).

Ces mesures portent sur des événements ; le nombre de **missions** pèse
surtout sur la feuille Gantt (une ligne par mission, 76 colonnes d'années).

## Limites structurelles

### 1. Excel n'est pas une base de données

| Contrainte | Valeur | Conséquence |
| --- | --- | --- |
| Lignes par feuille | 1 048 576 | Non atteint avant des siècles d'événements ; pas le facteur limitant. |
| Colonnes par feuille | 16 384 | Gantt = 76 colonnes d'années, marge confortable. |
| Formules par cellule | 8 192 caractères | Les formules du calendrier font ~400 caractères. |
| Mise en forme conditionnelle | des dizaines de milliers de règles possibles, mais chaque règle est évaluée par cellule | Gantt : `missions × 76 × (2 × agences + 2)` évaluations. |
| Macros | absentes (`.xlsx`) | Pas de reconstruction dynamique de la grille ; les filtres grisent l'agenda et alimentent un compteur, ils ne suppriment pas les événements du mois. |

**Seuils pratiques constatés :**

- **Calendrier** : 42 cellules de jour (2 `MATCH` chacune) + 30 lignes d'agenda
  (9 `INDEX/MATCH` chacune) + 1 `COUNTIFS` à 6 critères, soit ~400 recherches
  sur la feuille `Donnees`. À 100 000 événements : ~40 millions de comparaisons
  par recalcul, quelques secondes de latence à la première ouverture.
  Confortable jusqu'à ~50 000 événements.
- **Gantt** : une ligne par mission ; les missions datées sont coloriées et les
  missions sans date sont listées à part. Le volume du catalogue privé reste
  négligeable à cette échelle. 1 000 missions = 76 000 cellules et ~34 règles ;
  recalcul perceptible mais
  utilisable. Au-delà de ~3 000 missions, la feuille devient lourde à
  recalculer et à faire défiler : il faut la découper par décennie ou la
  remplacer par une vue web.
- **Agenda** : 20 000 événements produisent un classeur complet de 3,4 Mo
  (toutes feuilles confondues ; la feuille Agenda seule est plus légère).
  Au-delà de ~100 000 lignes, préférer un filtre côté base et une pagination.

### 2. Chaîne de production

- **Export complet à chaque fois** : le classeur est réécrit intégralement.
  À 20 000 événements, 21,5 s ; à 100 000, ~2 min. Si le fichier est ouvert
  dans Excel, Windows verrouille l'écriture : l'export échoue, il faut fermer
  le classeur.
- **Pas de macros** : la navigation repose sur des listes de validation
  (903 mois, 76 années à l'horizon par défaut) et des formules. Aucun bouton
  « mois suivant » n'est possible sans `.xlsm` et VBA, ce qui a été écarté pour
  la portabilité et la sécurité ; les listes année/mois restent la navigation
  la plus robuste.
- **Pas de synchronisation live** : une date modifiée en base est répercutée
  **au prochain export**, pas pendant que le fichier est ouvert.
- **Horizon auto-extensible** : le minimum reste 2032, mais `horizon_year()`
  prend la date la plus lointaine des événements, missions et phases. Un
  événement daté 2040 étend automatiquement les listes de mois, la vue annuelle
  et les colonnes du Gantt au prochain export (test automatisé).

### 3. SQLite et couche Python

| Point | État | Limite / parade |
| --- | --- | --- |
| Écritures | SQLite en mode WAL, un seul écrivain à la fois | Suffisant pour un usage mono-utilisateur ; pour plusieurs collecteurs concurrents, sérialiser ou passer à PostgreSQL. |
| Volume | 30 tables, index d'unicité | Plusieurs centaines de milliers de lignes restent dans le domaine confortable de SQLite. |
| Migrations | `Base.metadata.create_all()` | **Aucune migration automatique** : toute évolution de colonne exige un script manuel ou Alembic. |
| Audit des doublons | comparaison de noms normalisés | Complexité quadratique par bloc : à 20 000 missions, plusieurs millions de comparaisons. Prévoir un blocage par décennie/agence ou un index trigram. |
| Couverture | agrégations SQL | Rapide à cette échelle. |
| Snapshots | un fichier par collecte, SHA-256 | Croissance non bornée : prévoir une rotation (le flux NSSDCA complet pèse quelques Mo, les pages HTML s'accumulent). |
| Web Streamlit | chargement des lignes puis filtrage pandas | Aucune pagination : au-delà de ~10 000 missions, la première vue ralentit. Ajouter `st.cache_data`, des filtres SQL et une pagination. |
| Authentification web | absente | Interface locale uniquement ; ne pas exposer sur Internet sans reverse proxy et authentification. |
| Quota LL2 | ~15 requêtes/heure sans jeton | Une requête par exécution ; la collecte massive doit être planifiée et paginée. |

### 4. Ce qui tient plusieurs dizaines de milliers d'objets

- **La base relationnelle** : oui, sans changement majeur. Les index d'unicité
  et les jointures restent performants à cette échelle.
- **Les CSV** : oui (un fichier par table, écrit en flux).
- **Le classeur Excel** : oui pour l'**Agenda** et les feuilles de données
  (20 000 événements = 3,4 Mo). Non pour un Gantt de plusieurs milliers de
  missions et un calendrier recalculé sur 100 000 événements sans découpage.
- **L'interface web** : oui à condition d'ajouter pagination et cache ; en
  l'état, elle charge tout.

## Décisions recommandées avant l'import massif

1. **Découper l'Excel par décennie** dès que le catalogue dépasse ~50 000
   événements ou ~2 000 missions : un classeur par tranche, plus un index.
2. **Ajouter une pagination** à l'application web et des filtres SQL avant de
   dépasser ~10 000 missions.
3. **Passer à PostgreSQL** seulement si plusieurs écrivains concurrents ou un
   accès réseau sont nécessaires ; sinon SQLite reste adapté.
4. **Introduire Alembic** avant toute évolution du schéma en production.
5. **Borner les snapshots** par une rotation (30 jours pour le HTML, 12 mois
   pour les flux structurés).
6. **Surveiller l'horizon** : il s'étend déjà automatiquement ; vérifier
   seulement que le classeur reste lisible au-delà de ~2 100 colonnes annuelles.

Ces limites sont des constats mesurés ou des conséquences directes de
l'architecture, pas des prévisions de trafic.
