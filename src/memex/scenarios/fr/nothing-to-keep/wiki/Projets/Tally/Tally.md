---
type: projet
titre: Tally
resume: Tally tient les scores de nos soirées jeux de société, dans une page web qui marche sur un téléphone.
entites:
  - JavaScript
  - Caddy
---

# Tally

## En bref

Tally tient les scores de nos soirées jeux de société : une page web, faite pour un téléphone, où l'on
crée une partie, ajoute des joueurs et saisit les points manche par manche. Elle est servie par Caddy
sur le serveur de la maison. Les scores sont gardés dans le navigateur qui les a saisis.

## Grandes lignes

- Une seule page, sans framework : du JavaScript simple et une feuille de style.
- Une partie est une liste de manches ; le total est calculé à l'affichage, jamais stocké.
- L'allure des écrans est décrite dans [[Projets/Tally/Interface|Interface]].

## Décisions

- [[Projets/Tally/Décisions/2026-10-05 Pas de compte, un lien partagé par groupe|Pas de compte]] : un groupe partage un lien ; qui l'a peut saisir des scores.

## Questions ouvertes

- Les scores saisis sur un téléphone ne se voient pas sur un autre.
