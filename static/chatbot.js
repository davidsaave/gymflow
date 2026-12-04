(() => {
  const widget = document.querySelector(".chatbot");
  if (!widget) return;

  const panel = widget.querySelector("#chatbot-panel");
  const toggle = widget.querySelector(".chatbot-toggle");
  const close = widget.querySelector(".chatbot-close");
  const messages = widget.querySelector(".chatbot-messages");
  const suggestions = widget.querySelector(".chatbot-suggestions");
  const loading = widget.querySelector(".chatbot-loading");
  const gymSelect = widget.querySelector("#chatbot-gym");
  const refreshGyms = widget.querySelector(".chatbot-refresh");
  let faqUrl = widget.dataset.faqUrl;
  let pending = false;
  let version;

  const addMessage = (text, sender) => {
    const message = document.createElement("p");
    message.className = `chatbot-message ${sender}`;
    message.textContent = text;
    messages.append(message);
    messages.scrollTop = messages.scrollHeight;
  };

  const refreshFaqs = async ({ questionId, directory = false } = {}) => {
    if (pending) return;
    pending = true;
    gymSelect.disabled = true;
    refreshGyms.disabled = true;
    suggestions.setAttribute("aria-busy", "true");
    suggestions.querySelectorAll("button").forEach((button) => { button.disabled = true; });
    try {
      const url = new URL(faqUrl, location.origin);
      if (directory) url.searchParams.set("directory", "1");
      const response = await fetch(url, { cache: "no-store" });
      if (response.status === 429) {
        addMessage("Espera un momento antes de volver a consultar.", "bot");
        return;
      }
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (directory) {
        const options = data.gyms.map((gym) => new Option(gym.name, gym.faq_url));
        if (options.length) {
          gymSelect.replaceChildren(...options);
          const current = data.gyms.find((gym) => gym.id === data.gym_id);
          gymSelect.value = current?.faq_url ?? options[0].value;
          faqUrl = gymSelect.value;
        } else {
          gymSelect.replaceChildren(new Option("Sin gimnasios disponibles", ""));
        }
      }
      if (data.version !== version) {
        const buttons = data.faqs.map((faq) => {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "chatbot-suggestion";
          button.dataset.faqId = faq.id;
          button.textContent = faq.question;
          return button;
        });
        suggestions.replaceChildren(...buttons);
        version = data.version;
      }
      if (questionId) {
        const faq = data.faqs.find((item) => item.id === questionId);
        addMessage(faq?.answer ?? "La pregunta cambió. Elige una de las preguntas disponibles.", "bot");
      }
    } catch {
      addMessage("No se pudo consultar la información. Intenta nuevamente.", "bot");
    } finally {
      pending = false;
      gymSelect.disabled = !gymSelect.value;
      refreshGyms.disabled = false;
      suggestions.querySelectorAll("button").forEach((button) => { button.disabled = false; });
      loading.hidden = true;
      suggestions.removeAttribute("aria-busy");
    }
  };

  const setOpen = (isOpen) => {
    panel.hidden = !isOpen;
    toggle.setAttribute("aria-expanded", String(isOpen));
    if (isOpen) refreshFaqs({ directory: true });
  };

  toggle.addEventListener("click", () => setOpen(panel.hidden));
  close.addEventListener("click", () => setOpen(false));

  refreshGyms.addEventListener("click", () => refreshFaqs({ directory: true }));
  gymSelect.addEventListener("change", () => {
    faqUrl = gymSelect.value;
    version = undefined;
    suggestions.replaceChildren();
    messages.querySelectorAll(".chatbot-message:not(.chatbot-loading)").forEach((message) => {
      message.remove();
    });
    loading.hidden = false;
    refreshFaqs();
  });

  suggestions.addEventListener("click", (event) => {
    const button = event.target.closest(".chatbot-suggestion");
    if (!button || pending) return;
    addMessage(button.textContent, "user");
    refreshFaqs({ questionId: button.dataset.faqId });
  });
})();
