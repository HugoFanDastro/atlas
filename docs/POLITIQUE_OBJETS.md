# Politique — missions sans objet spatial

Une mission peut légitimement n'avoir aucun objet spatial. **L'absence n'est ni une
erreur ni une exclusion du catalogue** : elle est enregistrée avec un motif explicite
quand les sources le permettent, et l'audit la classe en information.

## Motifs normalisés

Champ `missions.object_absence_reason` :

| Code | Sens |
| --- | --- |
| `annulee-avant-construction` | Annulation avant construction d'un objet. |
| `annulee-apres-construction` | Objet construit, puis mission annulée ; aucun objet en orbite. |
| `materiel-reaffecte` | Matériel construit et réaffecté à une autre mission. |
| `jamais-atteint-phase-lancement` | Mission jamais parvenue à la phase de lancement. |
| `objet-non-identifie` | Objet probable mais non identifié dans les sources. |
| `non-documente` | Absence constatée, motif non établi. |

`missions.object_absence_note` conserve la justification courte et la source indirecte
(par exemple « statut NSSDCA Cancelled/Never Launched ; construction non documentée »).

## Règle de preuve

- On ne crée **jamais** un objet spatial pour « remplir » une fiche.
- On ne choisit pas entre « avant » et « après construction » sans source explicite.
- Un statut « annulée / Never Launched » justifie au plus `jamais-atteint-phase-lancement`,
  pas une affirmation sur la construction.
- Le motif `non-documente` est préférable à une classification inventée.
- Une modification de motif doit être justifiée et, à terme, citée par champ.

## État dans l'alpha publique

- Aucune donnée n'est distribuée : aucun décompte de missions ou d'objets n'est
  publié ici, car il ne serait pas reproductible depuis un clone public.
- Le modèle, les contraintes et les motifs d'absence sont publics et couverts par
  les tests autonomes.
- Les décomptes datés sont maintenus dans la base privée et ne sont publiés qu'avec
  leur date et leur méthode.

## Utilisation

- Fiche web : le motif est affiché dans « Objets spatiaux associés » ; à défaut, un
  message explicite indique que le motif n'est pas établi.
- Excel : colonnes **Motif absence objet** et **Note absence objet** dans `Missions`.
- CSV : `motif_absence_objet`, `note_absence_objet`.
- Audit : `atlas/audit/integrity.py` expose `absence_objets` en **info** ; l'absence
  ne bloque ni l'export, ni la fiche web, ni la campagne historique.

## Campagne 1957-1959

Les entrées de cette campagne ne doivent pas être rattachées à un objet par défaut. La
qualification mission/objet précède toute création ; la même règle s'applique à toute
campagne historique.
