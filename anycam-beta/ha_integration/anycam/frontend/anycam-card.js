/* AnyCam camera card (AnyCam 4.4.0, D10).
 *
 * A camera with a login: Home Assistant's own live picture card.
 * A camera with no login: AnyCam's own card for that camera, with its login
 * prompt, through Home Assistant's ingress (CrystalHeeler, 2026-12-06: the
 * dashboard shows the login prompt as AnyCam does). Ingress is open to
 * administrators only; other users see the camera's picture.
 *
 * A camera removed from AnyCam (B105, 4.4.2): the card hides itself, with no
 * warning box, through the dashboard's own visibility rule. In the dashboard's
 * edit mode it shows a note, so the card can be deleted. A camera that comes
 * back shows again.
 */
const ANYCAM_INGRESS_REFRESH_MS = 60000;
const ANYCAM_LOGIN_HEIGHT = "min(460px, calc(100dvh - 120px))";

class AnyCamCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) throw new Error("Choose an AnyCam camera");
    this._config = config;
    this._mode = null;
  }

  // The dashboard sets both while it is in edit mode (hui-card: preview, editMode)
  set preview(on) { this._setPreview(on); }
  get preview() { return !!this._preview; }
  set editMode(on) { this._setPreview(on); }
  get editMode() { return !!this._preview; }

  _setPreview(on) {
    if (!!on === !!this._preview) return;
    this._preview = !!on;
    this._mode = null;
    if (this._hass) this.hass = this._hass;
  }

  set hass(hass) {
    this._hass = hass;
    const st = hass.states[this._config.entity];
    if (!st) {
      const gone = this._preview ? "gone:edit" : "gone";
      if (gone !== this._mode) {
        this._mode = gone;
        this._renderGone();
      }
      return;
    }
    this._setHidden(false);
    const admin = !!(hass.user && hass.user.is_admin);
    const login = !!(st && st.attributes.logged_in === false && admin && st.attributes.ingress_path);
    const mode = login ? "login:" + st.attributes.anycam_id : "live";
    if (mode !== this._mode) {
      this._mode = mode;
      this._render(st);
    }
    if (this._inner) this._inner.hass = hass;
  }

  _setHidden(hide) {
    if (this.hidden === hide) return;
    this.hidden = hide;
    // hui-card listens for this and hides its own box, so no gap is left
    this.dispatchEvent(new CustomEvent("card-visibility-changed",
                                       {detail: {value: !hide}, bubbles: true, composed: true}));
  }

  _renderGone() {
    this._stopIngress();
    this._inner = null;
    this.innerHTML = "";
    if (this._mode !== "gone:edit") {
      this._setHidden(true);
      return;
    }
    this._setHidden(false);
    const card = document.createElement("ha-card");
    const note = document.createElement("div");
    note.style.cssText = "padding:16px;color:var(--secondary-text-color)";
    note.textContent = "This AnyCam camera was removed (" + this._config.entity + "). "
      + "Delete this card, or add the camera back in AnyCam. It is hidden outside edit mode.";
    card.appendChild(note);
    this.appendChild(card);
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
