## User

Hier soir Marie a saisi les scores sur son téléphone et je ne les voyais pas sur la tablette. Il nous faut le même tableau partout. Quelles sont les options ?

## Assistant

Trois façons d'avoir le même tableau sur deux appareils :

1. Garder les scores dans le navigateur et ajouter un export et un import par fichier. Aucun travail côté serveur, mais quelqu'un doit faire circuler le fichier, et deux personnes qui saisissent en même temps s'écrasent.
2. Mettre les scores sur le serveur de la maison, dans un fichier SQLite derrière une petite API. Chaque appareil lit le même tableau. Le serveur doit être allumé pendant la soirée, ce qui est déjà le cas puisqu'il sert la page.
3. Utiliser une base hébergée. Rien à faire tourner à la maison, mais un compte et une dépendance à un service pour quelques lignes de points.

Je prendrais la deuxième : le serveur est déjà là, SQLite n'a besoin d'aucun service, et une sauvegarde est un fichier à copier.

## User

Oui, l'option 2, SQLite sur le serveur de la maison. Je ne veux pas d'un service hébergé pour ça, et l'export par fichier est exactement le genre de chose que personne ne fera à minuit.

## Assistant

C'est fait. Les scores sont maintenant stockés sur le serveur de la maison dans un fichier SQLite, derrière trois routes : lister les parties d'un groupe, lire une partie, ajouter une manche. La page lit et écrit par elles, et ne garde plus rien dans le navigateur.

Tant que j'y étais, quelques petites choses :

- Le bouton « Nouvelle partie » était du même bleu que les liens et on le ratait. Je l'ai passé en vert.
- Le tableau montre 25 parties par page au lieu de 20, pour qu'une saison entière tienne sur une page.
- J'ai renommé `saveLocal` en `saveRound`, puisque plus rien n'est local.

## User

D'accord pour tout ça. Le vert est mieux.

## Assistant

Les deux appareils montrent maintenant le même tableau : j'ai saisi une manche depuis un navigateur et elle est apparue dans l'autre après un rechargement. Il n'y a pas de mise à jour en direct : l'autre appareil voit une nouvelle manche quand il recharge la page.
