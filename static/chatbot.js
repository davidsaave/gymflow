(() => {
  const widget = document.querySelector(".chatbot");
  if (!widget) return;

  const panel = widget.querySelector("#chatbot-panel");
  const toggle = widget.querySelector(".chatbot-toggle");
  const close = widget.querySelector(".chatbot-close");
  const messages = widget.querySelector(".chatbot-messages");
  const suggestions = widget.querySelector(".chatbot-suggestions");
  const loading = widget.querySelector(".chatbot-loading");
  let pending = false;
  let version;

  const addMessage = (text, sender) => {
    const message = document.createElement("p");
    message.className = `chatbot-message ${sender}`;
    message.textContent = text;
    messages.append(message);
    messages.scrollTop = messages.scrollHeight;
  };

  const refreshFaqs = async (questionId) => {
    if (pending) return;
    pending = true;
    suggestions.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(widget.dataset.faqUrl, { cache: "no-store" });
      if (response.status === 429) {
        addMessage("Espera un momento antes de volver a consultar.", "bot");
        return;
      }
      if (!response.ok) throw new Error();
      const data = await response.json();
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
      loading.hidden = true;
      suggestions.removeAttribute("aria-busy");
    }
  };

  const setOpen = (isOpen) => {
    panel.hidden = !isOpen;
    toggle.setAttribute("aria-expanded", String(isOpen));
    if (isOpen) refreshFaqs();
  };

  toggle.addEventListener("click", () => setOpen(panel.hidden));
  close.addEventListener("click", () => setOpen(false));

  suggestions.addEventListener("click", (event) => {
    const button = event.target.closest(".chatbot-suggestion");
    if (!button || pending) return;
    addMessage(button.textContent, "user");
    refreshFaqs(button.dataset.faqId);
  });
})();
