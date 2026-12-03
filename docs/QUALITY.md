# Qualité et fiabilité des informations

## Deux échelles distinctes

- Le **niveau A–D** qualifie une **source** (qui parle, avec quelle autorité).
- Le **verdict** qualifie une **information** (ce que l'ensemble des sources
  permet d'affirmer).

Un fait n'est jamais « vrai » parce qu'il est écrit dans une base : il est
**soutenu par des sources identifiées**, et le verdict rend ce soutien explicite.

## Niveaux de source

| Niveau | Définition | Exemples dans le registre |
| --- | --- | --- |
| **A** | Source primaire officielle : agence, opérateur, registre intergouvernemental | NSSDCA, NASA Science, ESA Science, UNOOSA |
| **B** | Archive institutionnelle ou publication scientifique | GCAT, CelesTrak, publications à comité de lecture |
| **C** | Source indépendante spécialisée, à recouper | Launch Library 2, presse spécialisée |
| **D** | Information provisoire ou non vérifiée | rumeur, annonce non confirmée, page en erreur |

Le niveau est stocké dans `sources.level` et affiché dans le classeur, le web
et les exports. Une source dont la page répond mais dont le contenu est une
erreur applicative **n'est pas** une source valide (cas NSSDCA Hubble et
Spoutnik le 22/11/2026) : elle est marquée en erreur et une anomalie est ouverte.

## Règles de verdict (implémentées dans `atlas/quality.py`)

| Situation | Verdict | Signification |
| --- | --- | --- |
| Au moins une source **A** | `confirme` | Fait officiel, utilisable comme référence. |
| Une source **B** | `confirme` | Archive ou publication institutionnelle. |
| Deux sources **C** indépendantes ou plus | `corrobore` | Fait recoupé, utilisable avec mention. |
| Une seule source **C** | `provisoire` | À ne pas publier comme définitif. |
| Uniquement des sources **D** | `insuffisant` | Jamais un fait établi, même répété. |
| Aucune citation | `sans-source` | N'entre pas dans le catalogue. |

Une source D **ne confirme jamais rien**, même présente plusieurs fois : la
répétition d'une rumeur n'est pas une corroboration. Deux URL du même
organismes ne sont pas nécessairement indépendantes ; l'indépendance se juge
sur l'origine éditoriale, pas sur le nombre de liens.

## Champs critiques, évalués individuellement

Le module ne s'arrête pas à un verdict global : il évalue **chaque champ
critique** séparément. Un verdict positif ne vaut jamais acquittement d'un
champ non documenté.

| Entité | Champs critiques |
| --- | --- |
| Mission | `name`, `status`, `launch_actual_at` |
| Objet spatial | `name`, `cospar_id` |
| Événement | `actual_datetime_utc` |
| Lancement | `launch_datetime_utc`, `status` |

`event.name` n'est **pas** un champ critique par convention : c'est un libellé
éditorial et non un fait que la source énonce. Le nom reste obligatoire dans le
modèle et les citations
existantes sont conservées ; seule l'exigence de citation par champ est levée
pour ce libellé. Une date d'événement, elle, reste un fait documenté : elle doit
être citée, qualifiée et cohérente entre sources.

Six états documentaires sont distingués :

| État | Signification | Bloquant |
| --- | --- | --- |
| `documente` | Valeur présente, citée par une source A/B ou deux C | non |
| `documentation-faible` | Valeur présente, mais une seule C (provisoire) ou uniquement des D | **oui** |
| `sans-citation` | Valeur présente, aucune citation rattachée à ce champ | **oui** |
| `contradictoire` | Les sources divergent sur ce champ (qualification `contradictoire`) | **oui** |
| `absent-justifie` | Pas de valeur, absence qualifiée (statut pré-lancement, lacune consignée, date explicitement inconnue) | non |
| `absent-non-justifie` | Pas de valeur et aucun motif documenté | non (signalé) |

Une citation `field_name = '*'` couvre tous les champs ; une citation sur un
autre champ ne couvre rien d'autre.

Une **absence justifiée n'est jamais une faute** : une mission annoncée n'a pas
de date de lancement réelle, un objet peut légitimement ne pas avoir de COSPAR,
un événement prévisionnel n'a pas de date réalisée. Ces cas sont listés dans
`justified_absences`. Une absence sans motif reste signalée dans
`unjustified_absences`, sans être sanctionnée : aucune valeur n'est affirmée,
donc rien n'est présenté comme certain.

La distinction entre information confirmée, estimée, planifiée, inconnue et
contradictoire est portée par les champs existants (`date_precision`,
`date_qualifier`, `confidence`) et n'est jamais écrasée par l'évaluation.

## Ce que le verdict ne dit pas

- Il ne garantit pas l'exhaustivité : une information confirmée peut être
  incomplète (une date de lancement exacte ne dit rien des phases suivantes).
- Il ne remplace pas la revue humaine pour les contradictions : deux sources A
  peuvent diverger (Hubble : 24/04/1990 côté NASA Science, 25/04/1990 dans le
  flux NSSDCA). La contradiction est conservée, tracée en anomalie, et aucune
  date n'est écrasée silencieusement.
- Il ne juge pas la précision : `date_precision` (jour, mois, année, fenêtre)
  et `date_qualifier` (confirmée, prévisionnelle, etc.) restent des champs
  distincts, affichés séparément dans le calendrier.

## Utilisation

```python
from atlas.quality import assess_entity, is_acceptable

assessment = assess_entity(session, "mission", mission.id)
assessment.verdict            # confirme | corrobore | provisoire | insuffisant | sans-source
assessment.levels             # {"A": 3, "C": 1}
assessment.missing_fields     # champs critiques sans aucune citation
assessment.fields             # {champ: FieldAssessment}
assessment.blocking_fields    # champs critiques non documentés, faibles ou contradictoires
assessment.justified_absences # absences qualifiées
assessment.unjustified_absences  # absences sans motif documenté
assessment.acceptable          # verdict positif ET aucun champ bloquant

is_acceptable(assessment)                       # verdict strict, champ par champ
is_acceptable(assessment.verdict)               # verdict global seul (compatibilité)
is_acceptable("confirme", fields=assessment.fields)  # variante explicite
```

Le module est en lecture seule : il ne modifie ni les sources ni les citations.
Les tests publics vérifient le schéma et les invariants autonomes ; les mesures sur
le catalogue historique relèvent de la suite privée et ne sont pas publiées ici.

## Effet attendu

Aucune donnée n'est modifiée par le module. Sur un catalogue documenté, le verdict
global et l'acceptabilité champ par champ peuvent diverger : c'est voulu. Un champ
critique sans citation dédiée reste bloquant, même lorsque le verdict global est
`confirme` ou `corrobore`. La correction d'un tel écart relève d'un **backfill de
citations** (un lot de données), jamais d'un assouplissement de la règle.

Les comptes d'acceptabilité ne sont pas publiés dans ce dépôt : ils dépendent d'un
jeu de données qui n'est pas distribué et ne seraient pas reproductibles depuis un
clone public. La méthode, elle, l'est entièrement.
