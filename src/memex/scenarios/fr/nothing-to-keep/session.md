## User

Quand je supprime une manche, le total en bas reste le même jusqu'à ce que je recharge. Tu peux regarder ?

## Assistant

Trouvé. La fonction qui supprime une manche la retire de la liste mais n'appelle pas celle qui redessine les totaux ; l'ajout d'une manche, lui, l'appelle. J'ai ajouté l'appel après la suppression.

## User

Ça marche. Il y a aussi une faute de frappe dans l'en-tête, « Scroes ».

## Assistant

Corrigé : l'en-tête affiche maintenant « Scores ». J'ai aussi lancé les tests : les onze passent.

## User

Merci, commite ça.

## Assistant

Commité : « Redraw the totals after a round is deleted; fix a typo in the header ».
