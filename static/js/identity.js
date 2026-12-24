// Nom retenu sur l'appareil (simple commodité, pas une authentification).
(function () {
  "use strict";

  var KEY = "ath_pseudo";
  var fallback = null;
  var openRequest = null;

  function byId(id) {
    return document.getElementById(id);
  }

  function get() {
    try {
      var saved = JSON.parse(window.localStorage.getItem(KEY));
      return saved && saved.id ? saved : fallback;
    } catch (err) {
      return fallback;
    }
  }

  function store(pseudo) {
    fallback = pseudo;
    try {
      if (pseudo) window.localStorage.setItem(KEY, JSON.stringify(pseudo));
      else window.localStorage.removeItem(KEY);
    } catch (err) {}
    render();
    document.dispatchEvent(
      new CustomEvent("ath:pseudo-changed", { detail: get() })
    );
  }

  // Le niveau choisi dans la fenêtre n'est envoyé qu'une fois, à l'inscription
  // suivante : une correction du Bureau n'est donc jamais écrasée ensuite.
  function newLevel(organizerId) {
    var me = get();
    return (me && me.id === organizerId && me.new_level) || null;
  }

  function levelSaved() {
    var me = get();
    if (!me || !me.new_level) return;
    me.experience_level = me.new_level;
    delete me.new_level;
    store(me);
  }

  function render() {
    var me = get();
    if (!byId("acting-bar")) return;
    byId("acting-known").hidden = !me;
    byId("acting-unknown").hidden = !!me;
    byId("acting-name").textContent = me ? me.name : "";
    byId("change-pseudo").textContent = me ? "Changer" : "Choisir mon nom";
  }

  function openPicker() {
    var dialog = byId("pseudo-modal");
    if (!dialog) return Promise.resolve(null);
    if (openRequest) openRequest(null);
    return new Promise(function (resolve) {
      var form = byId("pseudo-create-form");
      var input = byId("pseudo-new-name");
      var error = byId("pseudo-error");
      var submit = form.querySelector("button[type=submit]");
      var radios = form.querySelectorAll("input[name=experience_level]");
      var known = [];
      var touched = false;

      function finish(value) {
        if (openRequest !== finish) return;
        openRequest = null;
        form.removeEventListener("submit", onSubmit);
        form.removeEventListener("change", onChange);
        input.removeEventListener("input", suggestLevel);
        dialog.removeEventListener("close", onClose);
        byId("pseudo-close").removeEventListener("click", onClose);
        if (dialog.open) dialog.close();
        resolve(value);
      }

      function onClose() { finish(null); }

      function onChange(e) {
        if (e.target.name === "experience_level") touched = true;
      }

      function match() {
        var name = input.value.trim().toLocaleLowerCase("fr");
        return known.filter(function (o) {
          return o.name.toLocaleLowerCase("fr") === name;
        })[0];
      }

      // Nom déjà connu : son niveau enregistré est repris automatiquement.
      function suggestLevel() {
        if (touched) return;
        var found = match();
        radios.forEach(function (r) {
          r.checked = !!found && r.value === found.experience_level;
        });
      }

      function showError(text) {
        error.textContent = text;
        error.hidden = false;
      }

      function onSubmit(e) {
        e.preventDefault();
        var name = input.value.trim();
        error.hidden = true;
        if (name.length < 2) {
          showError("Indiquez votre nom (2 caractères minimum).");
          input.focus();
          return;
        }
        var chosen = form.querySelector("input[name=experience_level]:checked");
        submit.disabled = true;
        window.ath.apiFetch("/api/organizers/create/", {
          method: "POST",
          body: JSON.stringify({ name: name }),
        }).then(function (res) {
          var me = res.organizer;
          if (chosen && chosen.value !== me.experience_level) {
            me.new_level = chosen.value;
          }
          store(me);
          finish(me);
        }).catch(function (err) {
          showError(window.ath.errorText(err));
        }).finally(function () {
          submit.disabled = false;
        });
      }

      openRequest = finish;
      error.hidden = true;
      form.reset();
      input.value = (get() || {}).name || "";
      form.addEventListener("submit", onSubmit);
      form.addEventListener("change", onChange);
      input.addEventListener("input", suggestLevel);
      dialog.addEventListener("close", onClose);
      byId("pseudo-close").addEventListener("click", onClose);
      dialog.showModal();
      input.focus();
      input.select();

      loadNames().then(function (organizers) {
        known = organizers;
        suggestLevel();
      });
    });
  }

  // Suggestions de noms, partagées avec « Inscrire quelqu'un d'autre ».
  function loadNames() {
    return window.ath.apiFetch("/api/organizers/").then(function (data) {
      var options = data.organizers.map(function (o) {
        var option = document.createElement("option");
        option.value = o.name;
        return option;
      });
      byId("pseudo-names").replaceChildren.apply(byId("pseudo-names"), options);
      return data.organizers;
    }).catch(function () { return []; });
  }

  document.addEventListener("DOMContentLoaded", function () {
    render();
    var change = byId("change-pseudo");
    if (change) change.addEventListener("click", openPicker);
    var opener = byId("open-picker");
    if (opener) {
      opener.addEventListener("click", function () {
        openPicker().then(function (o) {
          if (o) window.location.href = "/mes-inscriptions/?organizer=" + o.id;
        });
      });
    }
  });

  window.ath.pseudo = {
    get: get,
    set: store,
    clear: function () { store(null); },
    newLevel: newLevel,
    levelSaved: levelSaved,
    openPicker: openPicker,
    loadNames: loadNames,
  };
})();
