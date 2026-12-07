/* AnyCam camera card (AnyCam 4.4.0, D10).
 *
 * A camera with a login: Home Assistant's own live picture card.
 * A camera with no login: AnyCam's own card for that camera, with its login
 * prompt, through Home Assistant's ingress (CrystalHeeler, 2026-12-06: the
 * dashboard shows the login prompt as AnyCam does). Ingress is open to
 * administrators only; other users see the camera's picture.
 */
const ANYCAM_INGRESS_REFRESH_MS = 60000;
const ANYCAM_LOGIN_HEIGHT = "min(460px, calc(100dvh - 120px))";

class AnyCamCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) throw new Error("Choose an AnyCam camera");
    this._config = config;
    this._mode = null;
  }

  set hass(hass) {
    this._hass = hass;
    const st = hass.states[this._config.entity];
    const admin = !!(hass.user && hass.user.is_admin);
    const login = !!(st && st.attributes.logged_in === false && admin && st.attributes.ingress_path);
    const mode = login ? "login:" + st.attributes.anycam_id : "live";
    if (mode !== this._mode) {
      this._mode = mode;
      this._render(st);
    }
    if (this._inner) this._inner.hass = hass;
  }

  async _render(st) {
    this._stopIngress();
    this.innerHTML = "";
    this._inner = null;
    if (this._mode.startsWith("login:")) {
      const card = document.createElement("ha-card");
      const frame = document.createElement("iframe");
      frame.title = "AnyCam login";
      frame.style.cssText = "display:block;width:100%;border:0;height:" + ANYCAM_LOGIN_HEIGHT;
      card.appendChild(frame);
      this.appendChild(card);
      await this._ingressSession();
      frame.src = st.attributes.ingress_path + "/?embed=" + encodeURIComponent(st.attributes.anycam_id);
      return;
    }
    const helpers = await window.loadCardHelpers();
    const el = helpers.createCardElement({
      type: "picture-entity", entity: this._config.entity,
      camera_view: "live", show_state: false, show_name: true,
    });
    el.hass = this._hass;
    this._inner = el;
    this.appendChild(el);
  }

  async _ingressSession() {
    // The same session cookie Home Assistant's add-on panels use
    try {
      const res = await this._hass.callWS({type: "supervisor/api", endpoint: "/ingress/session", method: "post"});
      const session = res.session;
      document.cookie = "ingress_session=" + session + ";path=/api/hassio_ingress/;SameSite=Strict"
        + (location.protocol === "https:" ? ";Secure" : "");
      this._ingressTimer = setInterval(() => {
        this._hass.callWS({type: "supervisor/api", endpoint: "/ingress/validate_session",
                           method: "post", data: {session}}).catch(() => {});
      }, ANYCAM_INGRESS_REFRESH_MS);
    } catch (err) {
      console.warn("AnyCam card: no ingress session", err);
    }
  }

  _stopIngress() {
    if (this._ingressTimer) clearInterval(this._ingressTimer);
    this._ingressTimer = null;
  }

  disconnectedCallback() {
    this._stopIngress();
    this._mode = null;          // drawn again when the card comes back
  }

  getCardSize() { return 5; }

  static getStubConfig(hass) {
    const id = Object.keys(hass.states).find(
      (e) => e.startsWith("camera.") && hass.states[e].attributes.anycam_id !== undefined);
    return {entity: id || ""};
  }
}

if (!customElements.get("anycam-card")) {
  customElements.define("anycam-card", AnyCamCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "anycam-card",
    name: "AnyCam camera",
    description: "An AnyCam camera. A camera with no login shows AnyCam's login prompt.",
  });
}
