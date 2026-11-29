const kind = document.querySelector("#id_kind");
const volume = document.querySelector("#volume-field");
if (kind && volume) {
  const input = volume.querySelector("input");
  function syncVolume() {
    const needsVolume = ["increase", "decrease"].includes(kind.value);
    volume.hidden = !needsVolume;
    input.disabled = !needsVolume;
    input.required = needsVolume;
  }
  kind.addEventListener("change", syncVolume);
  syncVolume();
}

for (const button of document.querySelectorAll("[data-copy]")) {
  button.addEventListener("click", async () => {
    const input = document.getElementById(button.dataset.copy);
    try {
      await navigator.clipboard.writeText(input.value);
      button.textContent = "کپی شد";
    } catch {
      input.select();
    }
  });
}
