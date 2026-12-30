/** What "Copy ticket" puts on the clipboard for the bookmark below. */
export type CopiedTicket = {
  subject: string;
  message: string;
  shots: { name: string; type: string; data: string }[]; // data: base64
};

/**
 * The "Fill ticket" bookmark. Staff click it on TextVerified's New Ticket form,
 * which has no API, and paste: it fills the form and never submits it.
 * Pasting, not reading the clipboard, so their site gets no clipboard permission.
 */
export const FILL_TICKET = `javascript:${encodeURIComponent(`(() => {
  const field = (name) => document.querySelector('[name="TicketDetails.' + name + '"]');
  if (!field("Content")) return alert("Open New Ticket and go on to the message box, then click Fill ticket again.");
  document.getElementById("vgh-fill")?.remove();
  const box = document.createElement("textarea");
  box.id = "vgh-fill";
  box.placeholder = "Press Ctrl+V to fill the ticket";
  box.style.cssText = "position:fixed;top:16px;left:50%;transform:translateX(-50%);z-index:2147483647;width:320px;height:64px;padding:16px;font-size:16px;color:#111;background:#fff;border:3px solid #0369a1;border-radius:8px";
  box.onpaste = (event) => {
    event.preventDefault();
    let ticket;
    try { ticket = JSON.parse(event.clipboardData.getData("text/plain")); } catch {}
    if (!ticket?.message || !ticket.shots) return alert("That is not a ticket. Press Copy ticket on the VerifyGH report, then paste again.");
    if (!field("Content")) return alert("The ticket form was closed. Open New Ticket again.");
    box.remove();
    const tell = (element) => ["input", "change"].forEach((type) => element.dispatchEvent(new Event(type, { bubbles: true })));
    const fill = (name, value) => { const element = field(name); if (element) { element.value = value; tell(element); } };
    fill("Subject", ticket.subject);
    fill("Content", ticket.message);
    const picker = field("Content").form.querySelector('input[type="file"]');
    if (!ticket.shots.length) return;
    if (!picker) return alert("Message filled. Attach the screenshot yourself.");
    const files = new DataTransfer();
    ticket.shots.forEach((shot) => files.items.add(new File([Uint8Array.from(atob(shot.data), (c) => c.charCodeAt(0))], shot.name, { type: shot.type })));
    picker.files = files.files;
    picker.dispatchEvent(new Event("change", { bubbles: true }));
  };
  document.body.append(box);
  box.focus();
})()`)}`;
