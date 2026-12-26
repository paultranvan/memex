---
type: projet
titre: Ledger
resume: Ledger tient les comptes de la maison dans des fichiers texte, importe les exports de la banque et fabrique les rapports lus sur un téléphone.
entites:
  - Python
  - rsync
  - git
---

# Ledger

## En bref

Ledger tient les comptes de la maison : un fichier texte par mois, rempli à partir des exports de la
banque, et des rapports statiques refaits après chaque import. Les données vivent dans un dépôt git à
elles, séparé du code.

## Grandes lignes

- Import : un export bancaire est téléchargé à la main, puis `ledger import` ajoute ses lignes au fichier du mois et donne à chacune une catégorie d'après les règles.
- Une ligne sans catégorie arrête l'import ; on corrige les règles, pas le fichier du mois.
- Rapports : une page par mois et une par an, en HTML statique, lues sur un téléphone.
- Sauvegardes : rsync recopie le dossier des données sur le NAS chaque nuit à 01:00 ; la copie sur le NAS est lisible telle quelle.
- Un mois est clos le 10 du mois suivant et n'est plus modifié ensuite.

## Décisions

- [[Projets/Ledger/Décisions/2026-10-19 Budget par enveloppes, fixé une fois par an|Budget par enveloppes, fixé une fois par an]] : des enveloppes par catégorie : fixées en janvier et revues seulement en juillet.
- [[Projets/Ledger/Décisions/2026-10-02 Justificatifs gardés en PDF à côté du fichier du mois|Justificatifs gardés en PDF à côté du fichier du mois]] : chaque justificatif est un PDF dans le dossier de son mois : il porte le nom de la ligne qu'il prouve.
- [[Projets/Ledger/Décisions/2026-09-14 Sauvegardes par rsync vers le NAS|Sauvegardes par rsync vers le NAS]] : rsync recopie le dossier sur le NAS chaque nuit : simple, et la copie est lisible telle quelle.
- [[Projets/Ledger/Décisions/2026-09-01 Bibliothèque standard de Python seulement|Bibliothèque standard de Python seulement]] : la bibliothèque standard seulement : rien à installer, rien à mettre à jour.
- [[Projets/Ledger/Décisions/2026-08-20 Règles de catégorisation gardées avec les données|Règles de catégorisation gardées avec les données]] : les règles vivent dans le dépôt des données, pas dans le code : ce sont des données.
- [[Projets/Ledger/Décisions/2026-08-09 Une seule devise|Une seule devise]] : une seule devise : un achat à l'étranger est saisi au montant débité par la banque.
- [[Projets/Ledger/Décisions/2026-07-28 Rapports en HTML statique|Rapports en HTML statique]] : les rapports sont des fichiers HTML statiques, refaits après chaque import : rien à lancer pour les lire.
- [[Projets/Ledger/Décisions/2026-07-15 Exports bancaires importés à la main, pas d'API bancaire|Exports bancaires importés à la main, pas d'API bancaire]] : les exports sont téléchargés et importés à la main : aucun mot de passe donné à un tiers.
- [[Projets/Ledger/Décisions/2026-07-03 Catégories fixées dans un fichier, pas en texte libre|Catégories fixées dans un fichier, pas en texte libre]] : les catégories viennent d'un seul fichier : une catégorie inconnue est une erreur à l'import.
- [[Projets/Ledger/Décisions/2026-06-21 Montants en centimes, en entiers|Montants en centimes, en entiers]] : des montants en centimes, en entiers : aucun arrondi nulle part.
- [[Projets/Ledger/Décisions/2026-06-10 Un fichier par mois|Un fichier par mois]] : un fichier par mois : des fichiers courts, et un mois clos n'est plus jamais touché.
- [[Projets/Ledger/Décisions/2026-06-02 Des fichiers texte plutôt qu'une base|Des fichiers texte plutôt qu'une base]] : du texte plutôt qu'une base : lisible avec n'importe quel éditeur, comparable dans git.

## Questions ouvertes

- Les justificatifs de plus de dix ans peuvent-ils être jetés ?
