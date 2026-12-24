// Actions sur une date du planning : participer, se retirer, et le panneau
// « Modifier » (type, niveau, autre personne, retrait).
(function () {
  "use strict";

  var list = document.getElementById("event-list");
  if (!list) return;

  var ath = window.ath;
  var rows = {};
  ath.rows = rows;

  function rowOf(el) {
    return el.closest(".event-card");
  }

  function writable(row) {
    return row.dataset.open === "true" && row.dataset.removed !== "1";
  }

  function toastError(err) {
    ath.toast(ath.errorText(err), true);
  }

  function put(row, path, body) {
    body.expected_event_version = parseInt(row.dataset.version, 10);
    return ath.apiFetch("/api/events/" + row.dataset.eventId + path, {
      method: "PUT",
      body: JSON.stringify(body),
    });
  }

  function putRegistration(row, organizerId, state, version, level) {
    var body = {
      organizer_id: organizerId,
      state: state,
      expected_version: parseInt(version || "0", 10),
    };
    if (level) body.experience_level = level;
    return put(row, "/registration/", body);
  }

  // Version de l'inscription existante (même retirée), exigée par le serveur.
  function join(row, organizerId, level) {
    return ath.apiFetch(
      "/api/organizers/" + organizerId + "/registrations/?history=1"
    ).then(function (data) {
      var found = data.registrations.filter(function (r) {
        return r.event_id === row.dataset.eventId;
      })[0];
      return putRegistration(
        row, data.organizer.id, "active", found ? found.version : 0, level
      );
    });
  }

  function showMsg(row, selector, text) {
    var el = row.querySelector(selector);
    if (!el) return;
    el.textContent = text;
    if (text) el.setAttribute("role", "alert");
    el.hidden = !text;
  }

  /* --- Affichage dépendant de l'appareil : « mes » dates et boutons --- */

  function myChip(row) {
    var me = ath.pseudo.get();
    return me
      ? row.querySelector('.organizer-name[data-organizer-id="' + me.id + '"]')
      : null;
  }

  rows.decorateRow = function (row) {
    var mine = myChip(row);
    row.querySelectorAll(".organizer-name").forEach(function (chip) {
      chip.classList.toggle("is-me", chip === mine);
    });
    row.classList.toggle("is-mine", !!mine);
    var join = row.querySelector(".join-btn");
    if (join) {
      join.textContent = mine ? "Me retirer" : "Je participe";
      join.setAttribute(
        "aria-label", join.textContent + " — " + join.dataset.date
      );
      join.classList.toggle(
        "btn-primary", !mine && row.dataset.fill !== "sufficient"
      );
      join.hidden = !mine && row.dataset.full === "true";
    }
    var toggle = row.querySelector(".edit-toggle");
    if (toggle) {
      var editing = row.dataset.editing === "1";
      toggle.textContent = editing ? "Fermer" : "Modifier";
      toggle.setAttribute("aria-expanded", String(editing));
      toggle.setAttribute(
        "aria-label", toggle.textContent + " — " + toggle.dataset.date
      );
    }
  };

  rows.decorate = function () {
    list.querySelectorAll(".event-card").forEach(rows.decorateRow);
  };

  function refreshDisplay() {
    rows.decorate();
    ath.months.refresh();
  }

  /* --- Je participe / Me retirer --- */

  function joinAsMe(row, me, retry) {
    if (!ath.live.begin(row)) return Promise.resolve();
    var level = ath.pseudo.newLevel(me.id);
    return join(row, me.id, level).then(function () {
      if (level) ath.pseudo.levelSaved();
      ath.toast("C'est noté, " + me.name + " !");
      return ath.live.end(row, true);
    }, function (err) {
      return ath.live.end(row, false).then(function () {
        var forgotten = err && (err.httpStatus === 404 || err.httpStatus === 400);
        if (forgotten && retry) {
          ath.pseudo.clear();
          return askThenJoin(row);
        }
        toastError(err);
      });
    });
  }

  function askThenJoin(row) {
    return ath.pseudo.openPicker().then(function (me) {
      if (!me || !row.isConnected || !writable(row)) return;
      if (myChip(row)) {
        ath.toast("Vous participez déjà à cette date.");
        return;
      }
      return joinAsMe(row, me, false);
    });
  }

  function withdraw(row, chip, isMe) {
    var name = chip.querySelector(".organizer-label").textContent.trim();
    var question = isMe
      ? "Vous retirer de cette date ?"
      : "Retirer " + name + " de cette date ?";
    if (!window.confirm(question) || !ath.live.begin(row)) return;
    return putRegistration(
      row, chip.dataset.organizerId, "withdrawn", chip.dataset.registrationVersion
    ).then(function () {
      ath.toast(isMe ? "C'est noté, vous ne participez plus à cette date." : "Nom retiré");
      return ath.live.end(row, true);
    }, function (err) {
      toastError(err);
      return ath.live.end(row, false);
    });
  }

  /* --- Panneau « Modifier » --- */

  function toggleEdit(row) {
    if (row.dataset.editing === "1") {
      if (row.querySelector(".event-note-form[data-dirty='1']")) {
        ath.toast("Enregistrez ou annulez d'abord votre note.", true);
        return;
      }
      var form = row.querySelector(".name-registration-form");
      if (form) resetNameForm(form);
      delete row.dataset.editing;
      ath.live.refresh(true).catch(function () {});
    } else {
      row.dataset.editing = "1";
      ath.pseudo.loadNames();
    }
    rows.decorateRow(row);
  }

  function resetNameForm(form) {
    form.reset();
    form.querySelector(".exp-choice").hidden = true;
    showMsg(rowOf(form), ".form-msg", "");
  }

  function addOther(form) {
    var row = rowOf(form);
    var name = form.elements.name.value.trim();
    if (form.dataset.locked === "1") return;
    if (name.length < 2) {
      showMsg(row, ".form-msg", "Indiquez un nom (2 caractères minimum).");
      return;
    }
    if (!ath.live.begin(row)) return;
    var chosen = form.querySelector("input[name=experience_level]:checked");
    var controls = form.querySelectorAll("input, button");
    controls.forEach(function (c) { c.disabled = true; });
    showMsg(row, ".form-msg", "");
    ath.apiFetch("/api/organizers/create/", {
      method: "POST",
      body: JSON.stringify({ name: name }),
    }).then(function (created) {
      return join(row, created.organizer.id, chosen && chosen.value);
    }).then(function () {
      resetNameForm(form);
      ath.toast(name + " est inscrit(e).");
      return ath.live.end(row, true);
    }, function (err) {
      showMsg(row, ".form-msg", ath.errorText(err));
      toastError(err);
      return ath.live.end(row, false);
    }).finally(function () {
      controls.forEach(function (c) {
        c.disabled = form.dataset.locked === "1" && c.name !== "name";
      });
    });
  }

  function paintType(select) {
    var option = select.options[select.selectedIndex];
    select.className = "event-type-select " +
      ((option && option.dataset.typeClass) || "type-unset");
  }

  function saveType(select) {
    var row = rowOf(select);
    if (!ath.live.begin(row)) {
      select.value = select.dataset.savedValue || "";
      return;
    }
    paintType(select);
    select.disabled = true;
    showMsg(row, ".type-msg", "");
    put(row, "/type/", { game_type_id: select.value || null }).then(function () {
      select.dataset.savedValue = select.value;
      return ath.live.end(row, true);
    }, function (err) {
      select.value = select.dataset.savedValue || "";
      paintType(select);
      showMsg(row, ".type-msg", ath.errorText(err));
      toastError(err);
      return ath.live.end(row, false);
    }).finally(function () {
      select.disabled = !writable(row);
    });
  }

  function saveLevel(select) {
    var row = rowOf(select);
    var chip = select.closest(".organizer-name");
    if (!writable(row) || !ath.live.begin(row)) {
      select.value = "";
      return;
    }
    select.disabled = true;
    putRegistration(
      row, chip.dataset.organizerId, "active",
      chip.dataset.registrationVersion, select.value
    ).then(function () {
      ath.toast("Niveau enregistré");
      select.blur();
      return ath.live.end(row, true);
    }, function (err) {
      select.value = "";
      toastError(err);
      select.blur();
      return ath.live.end(row, false);
    }).finally(function () {
      select.disabled = !writable(row);
    });
  }

  /* --- Événements (délégation : les lignes sont remplacées à la volée) --- */

  list.addEventListener("click", function (e) {
    var btn = e.target.closest("button");
    var row = btn && rowOf(btn);
    if (!row) return;
    if (btn.classList.contains("edit-toggle")) {
      toggleEdit(row);
    } else if (row.dataset.writing === "1" || !writable(row)) {
      return;
    } else if (btn.classList.contains("join-btn")) {
      var chip = myChip(row);
      var me = ath.pseudo.get();
      if (chip) withdraw(row, chip, true);
      else if (me) joinAsMe(row, me, true);
      else askThenJoin(row);
    } else if (btn.classList.contains("remove-registration")) {
      var target = btn.closest(".organizer-name");
      withdraw(row, target, target === myChip(row));
    }
  });

  list.addEventListener("change", function (e) {
    if (e.target.matches(".event-type-select")) saveType(e.target);
    else if (e.target.matches(".experience-edit")) saveLevel(e.target);
  });

  list.addEventListener("input", function (e) {
    var form = e.target.closest(".name-registration-form");
    if (!form || e.target.name !== "name") return;
    form.querySelectorAll("input[name=experience_level]").forEach(function (r) {
      r.checked = false;
    });
    form.querySelector(".exp-choice").hidden = !e.target.value.trim();
  });

  list.addEventListener("submit", function (e) {
    if (!e.target.matches(".name-registration-form")) return;
    e.preventDefault();
    addOther(e.target);
  });

  document.addEventListener("ath:pseudo-changed", refreshDisplay);
  refreshDisplay();

  // Le nom retenu peut avoir été renommé, fusionné ou supprimé par le Bureau.
  var saved = ath.pseudo.get();
  if (saved) {
    ath.apiFetch("/api/organizers/" + saved.id + "/registrations/").then(function (data) {
      var me = data.organizer;
      if (me.id === saved.id && me.name === saved.name) return;
      if (saved.new_level) me.new_level = saved.new_level;
      ath.pseudo.set(me);
    }, function (err) {
      if (err.httpStatus === 404 || err.httpStatus === 400) ath.pseudo.clear();
    });
  }

  // Lien direct vers une date (#date-…).
  var target = window.location.hash &&
    document.getElementById(window.location.hash.slice(1));
  if (target && list.contains(target)) {
    ath.months.select(target.closest(".month-group").dataset.month, { scroll: false });
    target.scrollIntoView();
  }
})();
