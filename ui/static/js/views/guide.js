/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — User guide
   The colleague guide (Desktop/HubDrive_Hosting/HubDrive_Colleague_Guide.pdf,
   24 Nov 2026) as a page of its own, so nobody needs the PDF. Static text;
   the only live part is who is signed in,
   from /whoami. Keep the two in step when either changes.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, esc } from "../api.js";

const PAGES = [
  ["#/overview", "Overview", "The numbers at a glance: how many startups, what's new this week, and the web-search credits left."],
  ["#/browse", "Browse & Search", "Search by name, topic or city, or switch to Semantic (AI) and describe what you need — “climate startups in Munich raising seed”. Click a row to open the startup."],
  ["#/ask", "Ask HubDrive", "Paste a partner's email or type a short request. HubDrive splits it into needs (you can edit them), searches our startups for each and marks every match Strong, Partial or Weak, quoting what we have stored. DACH only unless you change the rule. Takes a few minutes; you can leave the page. “Copy list” gives name, website and what makes each one special. Too few strong fits? “Look further on the web” shows the exact searches first — nothing leaves our computer until you click, and never the email or the partner's name."],
  ["#/usecases", "Use cases", "Every partner request and how far it is. Each has a Board: drag startups from Found to Shortlisted, Contacted, Replied, Meeting, Presented to partner. Pin a Top 3, set a next step with a date, keep notes. “Find contact emails” takes only the general address a startup publishes itself (info@, kontakt@) — never guessed. “Write first email” gives a draft in German or English that doesn't name the partner unless you tick it; you send it yourself."],
  ["#/reviews", "Review Inbox", "Changes HubDrive found but won't make on its own — a different city, a possible duplicate, “is this a startup?”. You decide."],
  ["#/onepager", "One-Pager", "A German and English one-page profile from a pitch deck or a website, in the GT Hub format, ready to send to a partner."],
  ["#/regional", "Regionale Unternehmen", "Established companies around Memmingen, for membership outreach. Separate from the startups."],
  ["#/ingestion", "Ingestion", "What HubDrive is collecting right now, and when it runs next. The full sweep runs Monday and Thursday at 05:00."],
  ["#/sources", "Sources", "The websites and newsletters HubDrive reads."],
  ["#/activity", "Activity", "Who changed or deleted what, with old and new values and the reason. What others did since you last looked is marked New."],
  ["#/trash", "Trash", "Everything deleted, for 30 days. Anyone can restore; only an admin can remove something for good."],
];

const STARTUP_STEPS = [
  ["Verify now (web)", "Checks the startup on the web and reads its own website and Impressum. Empty fields — website, address, contact email — are filled in with their source. It runs in the background: you can keep working and get a message when it's done."],
  ["Compare similar", "Other startups in HubDrive doing the same thing, with a short AI view on which fits better."],
  ["Interested / Not interested", "Your mark, so colleagues see it too."],
  ["History", "Every change to the record — who, when, and what it was before."],
];

export default {
  title: "User guide",

  mount(el) {
    el.innerHTML = `
      <div class="stack guide">
        <div class="card guide__intro">
          <div class="card__title" style="font-size:15px">What HubDrive is</div>
          <p>Our own startup database: about 3,300 startups from Germany, Austria and Switzerland, collected from public
          sources and checked by an AI. Use it to find startups for a partner's use case, read their
          profiles and prepare one-pagers.</p>
          <div id="guide-ai"><p class="dim" style="margin:0">Everything, including the AI, runs on one Mac in our office.
          No data goes to ChatGPT or any other cloud AI.</p></div>
          <div class="row guide__me" id="guide-me"></div>
        </div>

        <div class="card">
          <div class="card__title">Opening HubDrive</div>
          <ol class="guide__steps">
            <li><b>In the office, or on VPN.</b> From home, connect the company VPN first.</li>
            <li><b>Open the HubDrive address</b> in your browser and bookmark it.</li>
            <li><b>Sign in</b> with your company email and your password. Your email then shows at the top right.</li>
          </ol>
        </div>

        <div class="card">
          <div class="card__title">The pages</div>
          <div class="guide__pages">
            ${PAGES.map(([href, name, what]) => `
              <a class="guide__page" href="${href}"><b>${esc(name)}</b><span>${esc(what)}</span></a>`).join("")}
          </div>
        </div>

        <div class="card">
          <div class="card__title">Inside a startup</div>
          <dl class="guide__dl">
            ${STARTUP_STEPS.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}
          </dl>
        </div>

        <div class="grid-2">
          <div class="card">
            <div class="card__title">Good to know</div>
            <ul class="guide__list">
              <li><b>Results are leads, not facts.</b> Check the source before you send anything to a partner.</li>
              <li><b>Deleting needs a reason.</b> It goes to the Trash for 30 days, and anyone can restore it from there.</li>
              <li><b>Every change is saved with your name,</b> so others can see who changed what.</li>
              <li><b>Search words are never stored</b> in log files.</li>
              <li><b>Forgot your password?</b> Ask an admin to reset your sign-in; you get a new link to choose a new one.</li>
              <li><b>Deutsch or English:</b> the DE | EN switch at the top right. The moon button next to it switches light and dark. Both are remembered on your browser.</li>
            </ul>
          </div>
          <div class="card guide__dont">
            <div class="card__title">Please don't</div>
            <ul class="guide__list">
              <li>Put private personal data (home addresses, health or salary details) into notes or fields.</li>
              <li>Copy whole lists out of HubDrive and share them outside the company — send partners the one-pagers.</li>
              <li>Share your sign-in. Access is personal: a HubDrive admin adds each colleague on the People page.</li>
            </ul>
          </div>
        </div>

        <div class="card">
          <div class="card__title">Shortcuts</div>
          <div class="guide__keys">
            <span><kbd>⌘</kbd> <kbd>K</kbd> jump to any page or startup</span>
            <span><kbd>Esc</kbd> close a panel or clear a selection</span>
            <span>Review Inbox: <kbd>J</kbd> / <kbd>K</kbd> next and previous, <kbd>A</kbd> / <kbd>R</kbd> approve or reject</span>
          </div>
        </div>

        <p class="dim" style="font-size:12px;margin:0">Something wrong or not working? Tell a HubDrive admin.
        If HubDrive doesn't open at all, the office Mac may be off — an admin can see why.</p>
      </div>`;

    // What the AI promise really is right now (reasoning/cloud_llm.py): the
    // sentence above stays while no job uses the company GPT; once one does,
    // this says which jobs and what never goes there. Fixed sentences, the
    // job names in their own items, so the German translation finds them.
    api.cloudLlm().then((s) => {
      const box = el.querySelector("#guide-ai");
      const jobs = (s.tasks || []).filter((t) => t.routed);
      if (!box || !s.live || !jobs.length) return;
      box.innerHTML = `
        <p class="dim" style="margin:0">HubDrive runs on one Mac in our office. A few jobs also use the company GPT, GT Hub's own ChatGPT, approved by data protection:</p>
        <ul class="guide__list" style="margin:6px 0">${jobs.map((t) => `<li>${esc(t.label)}</li>`).join("")}</ul>
        <p class="dim" style="margin:0">Partner emails and partner names never go there. Names of people are replaced before anything is sent — except in one-pagers, which use the startup's own deck or website as it is — and email addresses and phone numbers are removed.</p>`;
    }).catch(() => {});

    api.whoami().then((me) => {
      const box = el.querySelector("#guide-me");
      if (!box) return;
      box.innerHTML = `<span class="chip">Signed in as ${esc(me.name)}</span>
           <span class="chip">${me.role === "admin" ? "Admin" : "Member"}</span>`;
    }).catch(() => {});
  },
};
