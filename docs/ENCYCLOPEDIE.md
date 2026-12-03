# Encyclopédie des missions — architecture et méthode

Cette phase ajoute une couche éditoriale et documentaire au catalogue existant, sans
remplacer les notions déjà séparées : **mission**, **objet spatial**, **lancement** et
**événement**. Les fiches pilotes et leurs données ne sont pas distribuées dans
l'alpha publique ; ce document décrit l'architecture et la méthode éditoriale.

## 1. Ce qui existait déjà et ce qui a été ajouté

Le modèle possédait déjà :

- `missions.description`, `objectives_primary`, `objectives_secondary`, `results` ;
- `mission_phases` pour les phases datées ;
- `mission_organisations` pour les partenariats ;
- `programmes`, `destinations`, `space_objects` et `object_missions` ;
- `sources` et `citations` pour la provenance ;
- `change_log` pour l’historique des modifications.

Ont été ajoutés sans dupliquer ces structures :

| Table / champ | Rôle |
|---|---|
| `mission_objectives` | objectifs **initial / révisé / atteint**, avec source propre |
| `missions.science_questions` | questions scientifiques ou techniques |
| `missions.operations_summary` | opérations prévues ou réalisées |
| `missions.architecture_summary` | véhicules, modules, architecture envisagée |
| `missions.expected_results` | résultats attendus |
| `missions.information_gaps` | informations explicitement manquantes |
| `instruments` | catalogue d’instruments, avec type, principe, mesure et statut |
| `mission_instruments` | instrument ↔ mission ↔ plateforme, avec rôle |
| `instrument_organisations` | développement, fourniture ou financement par une organisation |
| `external_links` | liens documentaires polymorphes, avec éditeur, type et date de vérification |
| `external_link_checks` | historique append-only des contrôles HTTP d'un lien |
| `organisations.description` | rôle général de l’agence, du laboratoire ou de l’entreprise |
| `instruments.component_class` / `parent_id` | classe de charge utile et hiérarchie (EASEP, PEN) |

`missions.results` reste le champ des **résultats effectivement obtenus**. Les objectifs
initiaux ne sont jamais transformés en résultats : ils sont dans `mission_objectives`
avec `stage = initial`, puis éventuellement une ligne `revise` ou `atteint`.

## 2. Objectifs

Une ligne d’objectif porte :

- `objective_type` : `principal`, `secondaire` ou `question-scientifique` ;
- `stage` : `initial`, `revise`, `atteint` ;
- une description, une source (`source_id`), une confiance et une note.

La fiche web affiche les trois étapes dans l’ordre. Le rapport pilote distingue
explicitement « objectif initial » et « objectif atteint ».

## 3. Instruments

Un instrument est une entité autonome, jamais une simple chaîne dans la mission :

- nom officiel, acronyme, type ;
- principe de mesure et paramètre étudié ;
- objectif scientifique ;
- statut : `confirme`, `selectionne`, `propose`, `annule`, `retire`, `inconnu` ;
- source primaire et confiance.

`mission_instruments` porte la mission, la plateforme (`space_objects`) et le rôle.
Ainsi, un même instrument peut être relié à l’orbiteur et à l’atterrisseur, comme
CONSERT pour Rosetta. `instrument_organisations` conserve les développeurs ou
fournisseurs documentés.

La classe `component_class` distingue neuf catégories : instrument scientifique,
ensemble d’expériences, charge utile, sous-système, équipement, plateforme, véhicule
spatial, système de déploiement et démonstrateur. `parent_id` porte la hiérarchie
documentée : **EASEP** est parent de **PSEP** et **LRRR** ; **PEN** (Lunar Penetrator)
est parent de **SEIS** et **HFP**. **LDD** et **SWC** sont des expériences additionnelles
de la mission Apollo 11, hors EASEP.

**Règle appliquée :** aucun instrument n’est ajouté par analogie. Une mission sans
liste d’instruments publiée garde un inventaire vide et une lacune explicite. Les
instruments retirés ou annulés restent visibles avec leur statut.

## 4. Agences et organisations

`organisations` est le catalogue unique des agences, laboratoires, instituts,
universités et entreprises. Il porte désormais :

- nom, sigle, type, pays, site officiel et description ;
- relations aux missions via `mission_organisations` et `missions.lead_organisation_id` ;
- relations aux programmes via `programmes.organisation_id` ;
- liens officiels dans `external_links`.

Le catalogue de cette phase contient 22 organisations, dont NASA, ESA, CNES, JAXA,
ISRO, CNSA, Roscosmos, DLR, ASI, MPS, JPL, APL, STScI, SwRI, MSSS, Honeybee,
LLNL, ISAS, MPE, LPG et Caltech.

## 5. Liens documentaires

`external_links` stocke :

- l’entité (`mission`, `programme`, `organisation`, `instrument`, `space_object`) ;
- l’URL, le titre et le type de ressource ;
- l’éditeur, le caractère officiel, la date de vérification et le code HTTP ;
- la source éventuelle.

Les liens officiels et les pages secondaires ne sont pas confondus : la colonne
`officiel` et l’éditeur sont visibles dans Excel, CSV et la fiche web. Une date de
vérification vide signifie **non vérifié pendant cette phase**, pas « valide ». Les liens ont été contrôlés par HTTP pendant la phase pilote ;
`external_link_checks` conserve chaque passage, y compris les 404, 403, 429 et
l’erreur réseau.

## 6. Provenance

Chaque objectif, instrument, description, question, opération et résultat est relié
à une source par `citations` ou `primary_source_id`. L’audit `provenance_encyclopedie`
vérifie :

- source obligatoire pour chaque objectif et instrument ;
- types et statuts fermés ;
- instrument relié à au moins une mission ;
- URL, titre, éditeur et type d’entité pour chaque lien ;
- source obligatoire pour tout lien marqué officiel.

Le contrôle porte le total à **13 contrôles**, sans erreur ni avertissement sur la
base actuelle.

## 7. Missions futures

Dragonfly est la fiche future pilote. La fiche sépare :

- objectifs officiellement annoncés ;
- instruments officiellement listés (DraMS, DraGNS, DragonCam, DrACO, DraGMet) ;
- état de développement, sans transformer la sélection en disponibilité opérationnelle ;
- date NET juillet 2028 (précision `mois`) et arrivée fin 2034 (précision `annee`),
  présentées comme des objectifs prévisionnels ;
- lacunes : date exacte, maturité finale des instruments, résultats inexistants.

Une mission future sans instruments publiés resterait valide : la fiche afficherait
« aucun instrument documenté » et non une liste inventée.

## 8. Missions annulées et historiques

Lunar-A est la fiche annulée pilote. Elle conserve :

- l’objectif initial : structure interne et origine de la Lune ;
- la destination : Lune ;
- l’architecture : sonde mère et deux pénétrateurs ;
- les instruments prévus : sismomètres, flux thermique, caméra ;
- la raison de l’annulation : développement des pénétrateurs, composants de la sonde
  mère obsolètes et adhésifs durcis ;
- l’absence de résultats de vol.

Apollo 11, Voyager 1, Hubble et Rosetta conservent leurs objectifs historiques et
leurs résultats effectifs avec des sources distinctes. Aucune mission annulée n’est
classée comme un échec après lancement. Hubble conserve douze instruments, dont WFPC,
HSP, FOS et GHRS ajoutés, et NICMOS au statut `inactif` ; cinq missions de maintenance
(SM1 à SM4) sont des événements distincts.

## 9. Interfaces

- **Web** : nouvelles vues `Agences` et `Instruments` ; fiche mission avec onglets
  Objectifs, Instruments, Déroulement & résultats, Documentation ; liens cliquables.
- **Excel** : 25 feuilles, dont `Objectifs`, `Instruments`, `Liens` et `Historique dates` ; la feuille
  `Missions` porte les questions, opérations, résultats attendus/obtenus et lacunes.
- **CSV** : 14 fichiers, dont `objectifs.csv`, `instruments.csv`, `liens.csv`,
  `organisations.csv` et `historique_dates.csv` ; `missions.csv` reste la table de
  référence avec les identifiants.

Les identifiants (`mission_id`, `instrument_id`, `organisation_id`, `source_id`)
permettent de relier les fichiers sans recopier les libellés.

## 10. Sources des fiches pilotes

Sources effectivement lues pendant cette phase :

| Source | Usage |
|---|---|
| [NASA — Apollo 11 Mission Overview](https://www.nasa.gov/history/apollo-11-mission-overview/) | objectifs, chronologie, EASEP, résultats |
| [NASA — Voyager Instruments](https://science.nasa.gov/mission/voyager/instruments/) | dix instruments, états et objectifs |
| [NASA — Voyager](https://science.nasa.gov/mission/voyager/) | statut et heliopause 2012 |
| [NASA — Hubble Observatory](https://science.nasa.gov/mission/hubble/observatory/) | orbite, miroir, servicing, 1,7 M observations |
| [NASA — Hubble Instruments](https://science.nasa.gov/mission/hubble/observatory/design/instruments) | instruments actuels et passés |
| [ESA — Rosetta Orbiter Instruments](https://sci.esa.int/web/rosetta/-/35061-instruments) | onze instruments de l’orbiteur |
| [ESA — Rosetta](https://www.esa.int/Science_Exploration/Space_Science/Rosetta) | objectifs, partenaires, résultats |
| [ESA — Rosetta factsheet](https://www.esa.int/Science_Exploration/Space_Science/Rosetta/Rosetta_factsheet) | instruments Philae, jalons |
| [NASA — Dragonfly](https://science.nasa.gov/mission/dragonfly/) | mission future, dates, objectifs |
| [NASA — Dragonfly instruments](https://science.nasa.gov/mission/dragonfly/spacecraft-and-instruments/) | cinq instruments et développeurs |
| [ISAS/JAXA — LUNAR-A](https://www.isas.jaxa.jp/en/missions/spacecraft/others/lunar-a.html) | objectifs, pénétrateurs, annulation |

La page d’archive EASEP (`nasa-apollo11-easep`) a été identifiée par recherche mais
n’a pas été ouverte en HTTP pendant cette phase ; elle est enregistrée sans date de
vérification. Les liens de maintenance Hubble, New Frontiers et certaines pages
d’agences restent également non vérifiés.

## 11. Lacunes et prochaines étapes

- Les missions hors pilotes n’ont pas encore toutes un inventaire d’instruments ; ne
  pas remplir par analogie.
- Les dates de conception/développement et les historiques de modification d’objectifs
  ne sont pas disponibles pour la plupart des pilotes.
- Les liens doivent être vérifiés périodiquement (`verified_at`, code HTTP).
- Les fiches pilotes doivent être relues par un spécialiste avant généralisation.
- Étendre ensuite par lots : d’abord les missions disposant d’une page officielle
  d’instruments, ensuite les missions futures, puis les missions annulées.
- Ne pas importer de candidats en masse pendant cette phase.

## 12. Commandes

```bash
python scripts/init_db.py --no-seed    # schema idempotent, sans donnees
python scripts/schema_doc.py           # docs/SCHEMA.md + docs/schema.sql
python -m pytest -q tests/
```

Les outils internes de generation des fiches (seed encyclopedique, rapports,
exports de production) ne sont pas distribues ; seuls le modele, le schema et les
tests autonomes sont publics.
