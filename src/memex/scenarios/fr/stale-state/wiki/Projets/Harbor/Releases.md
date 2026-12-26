---
type: synthese
titre: Releases
resume: D'un push sur la branche release à la bascule sur le serveur, et comment revenir en arrière.
entites:
  - GitHub
---

# Releases

Un push sur la branche `release` d'une application est vu par le serveur en moins d'une minute. Il
construit le commit dans un bac à sable sans réseau, lance le test de fumée, puis bascule le lien
`current`. Revenir en arrière, c'est basculer le lien vers la construction précédente ; les données ne
sont pas ramenées en arrière.
