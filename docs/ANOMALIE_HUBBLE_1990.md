# Anomalie Hubble — 24 ou 25 avril 1990 ?

## Faits conservés séparément

| Trace | Date | Source | Qualification |
| --- | --- | --- | --- |
| Lancement de la mission | **24/04/1990** | NASA Science, page mission Hubble (niveau A) | `historique-verifiee`, `confirme` |
| Entrée NSSDCA | **25/04/1990** | flux `chronology.xml` (niveau A) | `contradictoire`, `non-confirme` |

Le lancement reste `missions.launch_actual_at = 1990-04-24`. L'entrée NSSDCA est
l'événement `event#30`, de type `jalon-documentaire`, volontairement distinct. Aucune
des deux dates n'a été remplacée ni fusionnée.

## Interprétations possibles

1. **Lancement le 24, déploiement le 25** : Hubble est déployé depuis Discovery le
   lendemain du lancement ; le flux NSSDCA daterait le déploiement, pas le tir.
2. **Décalage UTC / date locale** : une partie de la chronologie peut utiliser une date
   locale ou un arrondi de journée.
3. **Mise en orbite / séparation** : le 25 pourrait correspondre à une étape de mise en
   service, selon la définition retenue.
4. **Erreur ou arrondi NSSDCA** : la fiche NSSDCA détaillée du 25/04 était en page
   d'erreur lors du contrôle ; le flux XML ne précise pas l'étape.

## Ce qui permettrait de trancher

- la fiche NMC Hubble complète (heure et étape) ;
- la chronologie officielle STS-31 de la NASA ;
- un communiqué de la NASA daté du 24 ou 25 avril 1990 ;
- une source explicite qui distingue « launch » et « deployment ».

## Décision

**Aucune décision n'est prise.** L'anomalie #3 reste ouverte. Les deux traces sont
consultables, l'une comme lancement confirmé, l'autre comme événement documentaire
contradictoire non confirmé. Aucun calcul de calendrier ne doit présenter le 25 comme un
lancement confirmé.
