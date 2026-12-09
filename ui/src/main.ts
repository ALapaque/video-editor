import { createApp } from "vue";
import App from "./App.vue";
import { loadPrefs } from "./prefs";
import "./style.css";

// Réglages gardés d'un lancement à l'autre (mode, qualité de lecture, volume…) : lus auprès du
// moteur avant le premier affichage, pour que l'écran ne change pas d'avis juste après.
void loadPrefs().then(() => createApp(App).mount("#app"));
