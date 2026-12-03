# Méthode — dates d'annonce, prévisions et reports

## Principe

Une date historique n'entre dans l'Atlas que si elle est **liée à une source**, à une
**date de publication de cette source** et à un **niveau de confiance** (A–D). Aucune
date n'est estimée, interpolée ou déduite d'une autre.

## Quatre types de dates

`mission_launch_date_history.date_kind` :

| Type | Sens | Champ courant mis à jour |
| --- | --- | --- |
| `annonce-initiale` | Première annonce officielle de la mission. | `missions.announced_at` |
| `previsionnelle` | Date de lancement annoncée/prévue. | `missions.launch_planned_at` |
| `report` | Nouvelle date après un report documenté. | `missions.launch_planned_at` |
| `date-reelle` | Date effectivement réalisée. | `missions.launch_actual_at` |

Une nouvelle prévision ou un report **ne supprime pas** l'ancienne ligne : celle-ci reçoit
`superseded_at` et reste consultable. L'annonce initiale est historisée séparément des
prévisions de lancement.

## Champs obligatoires

Chaque ligne de `mission_launch_date_history` porte :

- `planned_date` : la date annoncée/prévue/reportée ;
- `date_kind` : l'un des quatre types ;
- `precision` : `heure`, `jour`, `mois` ou `annee` ;
- `status` : `previsionnelle`, `confirmee`, `realisee` (ou statut documentaire
  équivalent) ;
- `source_id` : la source qui l'affirme ;
- `published_at` : la date de publication de cette source ;
- `confidence` : A, B, C ou D ;
- `reason` : le motif ou la citation courte ;
- `recorded_at` / `superseded_at` : traçabilité interne.

Le CLI refuse une ligne sans source, sans date de publication ou avec une confiance
invalide. Une revue peut constater qu'une source n'a pas de date de publication : dans ce
cas, la date n'est pas enregistrée comme certaine ; elle reste un candidat à documenter.

Une date au mois ou à l'année n'est jamais complétée par un jour arbitraire. Par exemple,
la prévision Dragonfly est `2028-07` avec `precision = mois` et un statut prévisionnel ;
l'arrivée « fin 2034 » est une année, pas le 1er janvier 2034 présenté comme certain.

## Enregistrement par CSV

Créer un fichier avec les colonnes :

```csv
mission_slug,date_kind,date,reason,source_slug,published_at,confidence,qualifier
```

Exemple de **structure** (les valeurs sont des espaces à remplir, pas des faits) :

```csv
mission_slug,date_kind,date,reason,source_slug,published_at,confidence,qualifier
apollo-11,annonce-initiale,AAAA-MM-JJ,Annonce du programme,nasa-nssdca-apollo11,AAAA-MM-JJ,B,annoncee-officiellement
apollo-11,previsionnelle,AAAA-MM-JJ,Premiere fenetre annoncee,nasa-nssdca-apollo11,AAAA-MM-JJ,B,previsionnelle
apollo-11,report,AAAA-MM-JJ,Fenetre revisee,nasa-nssdca-apollo11,AAAA-MM-JJ,B,previsionnelle
```

L'import se fait par un outil CLI interne (non distribué dans l'alpha publique) :
**dry-run par défaut**, écriture uniquement avec `--apply`, validation ligne par ligne
et annulation totale si une ligne est invalide. Le format ci-dessus est le contrat
de données, pas une commande du dépôt public.

## Recherche des sources

1. Page mission de l'agence (NASA, ESA, JAXA, CNSA…) et communiqués de presse.
2. Archive NSSDCA / NMC, notamment `chronology.xml` et les fiches `display.action?id=...`.
3. Documents de programme (press kits, budgets, rapports d'audit) pour les reports.
4. Pour l'URSS/Russie, recouper NSSDCA avec une histoire de programme ou une source
   institutionnelle ; le registre actuel ne contient pas de source soviétique primaire.

La date de publication est celle de la page/du document, pas la date de consultation.
Si elle est absente, ne pas l'inventer : signaler la lacune.

## Audit

`check_mission_date_provenance` vérifie source, type, confiance et date de publication.
Une date sans source ou sans publication est signalée ; elle n'est pas silencieusement acceptée.
`mission_history()` et la fiche web exposent le type, la source, la publication, la
confiance, le motif et la date de remplacement.

## Exports

Le même contenu est disponible :

- dans la feuille Excel **Historique dates** (25 feuilles au total) ;
- dans l'export CSV (14 fichiers au total) ;
- dans la vue web de la fiche mission.

Les exports affichent le type, la date annoncée, la précision, le statut, la
qualification, la source, la publication, la raison, la confiance, la date
d'enregistrement et la date remplacée. Aucune ligne remplacée n'est supprimée.

## État dans l'alpha publique

L'alpha publique ne distribue aucune donnée : les mécanismes d'historique sont donc
testés sur base temporaire, avec des valeurs synthétiques. Aucun chiffre de
production et aucune ligne réelle ne sont publiés ici ; l'absence de données n'est
pas présentée comme une validation.

## Limites actuelles

Les autres missions du socle n'ont pas encore d'annonce ou de report séparément sourcé.
Le mécanisme, le CLI et les contrôles sont testés ; les valeurs seront ajoutées après
revue, jamais par estimation.

## Application au lot 1957-1959

Les lancements du lot sont datés en **UTC** dans `missions.launch_actual_at` et
`launches.launch_at`. Lorsque la source donne une date locale différente, elle est
conservée dans un événement distinct plutôt que d'être écrasée. Quatre cas sont
documentés :

| Mission | Date locale conservée | Date UTC retenue |
| --- | --- | --- |
| Explorer 1 | 31 janvier 1958 (Floride) | 1er février 1958 |
| Beacon 1 | 23 octobre 1958 | 24 octobre 1958 |
| SCORE | 18 décembre 1958 | 19 décembre 1958 |
| Luna 1958B | 12 octobre 1958 (NSSDCA) | 11 octobre 1958 |

Ces choix sont des conventions de stockage, pas des affirmations sur l'heure exacte. Les
événements de date contradictoire sont marqués `contradictoire` et les deux valeurs sont
conservées. Aucune date annuelle ou mensuelle n'a été complétée par un jour fictif.

La mention d'un échec de Spoutnik 3 au 3 février 1958, trouvée dans une chronologie NASA de
vulgarisation, n'a **pas** été enregistrée comme tentative : les sources spécialisées retiennent
le 27 avril 1958. La contradiction est signalée dans le rapport de lot interne
(non distribué).
