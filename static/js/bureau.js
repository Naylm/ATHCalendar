(function () {
  "use strict";

  var list = document.getElementById("preview-list");
  if (list) {
    function sync() {
      var chosen = Array.prototype.slice
        .call(document.querySelectorAll(".preview-check:checked"))
        .map(function (box) { return box.value; })
        .join(",");
      var field = document.getElementById("id_selected_dates");
      if (field) field.value = chosen;
    }
    list.addEventListener("change", sync);
    document.querySelectorAll("form").forEach(function (form) {
      form.addEventListener("submit", sync);
    });
    sync();
  }

  // Visibilité et disponibilité : enregistrées dès le changement, sans recharger.
  // Une seule écriture à la fois, car chacune fait avancer la révision commune.
  var pending = false;

  function setValue(row, name, value) {
    row.querySelectorAll("input[name='" + name + "']").forEach(function (field) {
      field.value = value;
    });
  }

  function applyState(row, data) {
    var ev = data.event;
    row.querySelector("input[name='visible']").checked = !ev.is_hidden;
    row.classList.toggle("is-hidden", ev.is_hidden);
    row.querySelector(".visibility-status").hidden = !ev.is_hidden;
    var select = row.querySelector("select[name='availability']");
    select.value = select.dataset.state = ev.availability;
    setValue(row, "expected_version", ev.version);
    if (typeof data.revision === "number") {
      setValue(document, "expected_revision", data.revision);
    }
  }

  function setMsg(row, text) {
    var msg = row.querySelector(".visibility-msg");
    msg.textContent = text;
    msg.hidden = !text;
  }

  function autosave(form, control, revert) {
    var row = form.closest(".bureau-event");
    if (pending) {
      revert();
      return;
    }
    var body = new FormData(form);
    var controls = document.querySelectorAll(
      ".visibility-form input[name='visible'], .availability-form select"
    );
    pending = true;
    controls.forEach(function (c) { c.disabled = true; });
    setMsg(row, "");
    fetch(form.getAttribute("action") || window.location.pathname, {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
      body: body,
    }).then(function (response) {
      if (response.redirected) throw { message: "Reconnectez-vous au Bureau." };
      return response.json().then(function (data) {
        if (data.event) applyState(row, data);
        else revert();
        if (response.ok) {
          window.ath.toast("Enregistré");
        } else {
          setMsg(row, (data.error && data.error.message) ||
            "Impossible de modifier la date. Réessayez.");
        }
      }, function () {
        throw { message: "Actualisez la page avant de réessayer." };
      });
    }).catch(function (err) {
      revert();
      setMsg(row, err instanceof Error || !err.message
        ? "Impossible de modifier la date. Réessayez." : err.message);
    }).finally(function () {
      pending = false;
      controls.forEach(function (c) { c.disabled = false; });
      control.focus({ preventScroll: true });
    });
  }

  document.querySelectorAll(".visibility-form").forEach(function (form) {
    var box = form.querySelector("input[name='visible']");
    box.addEventListener("change", function () {
      var previous = !box.checked;
      autosave(form, box, function () { box.checked = previous; });
    });
  });

  document.querySelectorAll(".availability-form[data-autosave]").forEach(function (form) {
    var select = form.querySelector("select");
    form.querySelector("button").hidden = true;
    select.addEventListener("change", function () {
      autosave(form, select, function () { select.value = select.dataset.state; });
    });
  });

  var autoFilter = document.querySelector("form[data-auto-filter]");
  if (autoFilter) {
    var select = autoFilter.querySelector("select");
    if (select) {
      select.addEventListener("change", function () {
        autoFilter.requestSubmit();
      });
      var fallback = autoFilter.querySelector("[data-filter-submit]");
      if (fallback) fallback.hidden = true;
    }
  }

  document.querySelectorAll("[data-confirm]").forEach(function (btn) {
    btn.addEventListener("click", function (e) {
      if (!window.confirm(btn.dataset.confirm)) {
        e.preventDefault();
      }
    });
  });
})();
