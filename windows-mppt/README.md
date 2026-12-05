# Boucan / Solar — Windows

Moniteur MPPT Powertech MP3749 par USB-RS485. Le port FTDI est présélectionné quand il est détecté. Débit 115200, adresse 1, 8N1.

## Utilisation

1. Connecter le régulateur.
2. Ouvrir Réglages. Les valeurs actuelles sont lues automatiquement.
3. Modifier les champs souhaités. Les réglages de batterie, de charge et de protection sont éditables ensemble.
4. Appliquer, vérifier le récapitulatif puis confirmer. Les valeurs sont relues après chaque écriture.

Pour le lithium, les tensions de boost et d'égalisation doivent être identiques, de même que la limite de charge et le retour surtension. Suivre les limites du constructeur de la batterie et du BMS.

## Validation sur le MP3749

Test réel sur COM3, firmware présent sur l'appareil le 5 décembre 2026. Les 28 mesures et 28 réglages de l'interface ont répondu. Une écriture isolée du floating échoue (exception Modbus 04), alors que FC16 sur 0x9003–0x900E en bloc fonctionne, même avec le profil LiFePO4 (type 4). Le passage vers User via le bloc complet 0x9000–0x900E a aussi été testé. Les seuils de température 0x9017–0x901A sont envoyés ensemble.

Écritures avec changement effectif et lecture retour : capacité, floating, durée du boost, rétroéclairage. Les autres réglages affichés ont accepté une réécriture de leur valeur actuelle. Tous les réglages initiaux ont été restaurés et relus après les tests. Le réglage du type et de la tension nominale peut avoir des effets sur les seuils, donc le profil complet est envoyé ensuite. Les registres lithium 0x9010/0x9011 répondent, mais l'échelle exacte de ce firmware reste à vérifier avant de les proposer en édition.

## Compilation

Python 3.11 ou 3.12, depuis ce dossier :

```powershell
python -m pip install -r requirements.txt
python app.py
python -m PyInstaller --onefile --windowed --name BoucanSolar app.py
```

Le workflow Windows produit BoucanSolar-Windows à chaque mise à jour de la branche windows-mppt.

Sources : [manuel MP3749](https://media.jaycar.com.au/product/resources/MP3749_manualMain_113260.pdf), [protocole EPEVER](https://husatech.de/mediafiles/Sonstiges/Modbus_Register.pdf), [epevermodbus](https://github.com/rosswarren/epevermodbus/blob/main/epevermodbus/driver.py).
