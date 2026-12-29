# Simple Inbox — Project Charter

| Field | Value |
| --- | --- |
| Project | Simple Inbox |
| Line | Simple, alongside SimpleBar and Simple Write |
| Document | Project Charter |
| Version | 1.1 |
| Date | 29 December 2026 |
| Status | Draft for approval |
| Owner | Mahtabul Al Nahian |
| Deadline | 22 January 2027 for the public post and Devin Project Gallery; 26 January 2027 for the DevChangeMakers gallery |
| Build support | Devin Max subscription and Devin Bots |

## 1. Purpose

People save useful things and never open them again: a reel with a repo name, a screenshot of a setup guide, a PDF of lecture notes. Later, when they ask an AI agent to use that material, the agent cannot see it.

Simple Inbox gives a person one place to send those items. The app extracts what each item says and shows, keeps the original source, and lets the person's AI agent read the saved items on request.

The promise is one action: send it, then ask your agent.

## 2. Who it is for

- Students who collect tutorials, notes, and event resources.
- Developers who save coding tips and want their agent to use them.
- Anyone who already uses an AI assistant and wants that assistant to remember specific items they chose to save.

The first release is for the owner and a small group of testers.

## 3. What the first release does

A tester can:

1. Open a web page and paste a public video link, upload a screenshot, or upload a PDF.
2. See the item move from processing to ready, or see a clear failure message.
3. Open a saved item and read its title, source link, short summary, transcript or extracted text, and any on-screen text the app found.
4. Connect an AI client once.
5. Ask the agent a question such as "what did I save about project setup?" and get an answer that cites the saved items.
6. Delete a saved item.

The first release supports three input types:

| Input | What the app extracts |
| --- | --- |
| Public video link | Title or caption when available, spoken transcript, and text visible in sampled frames |
| Screenshot or image | Text in the image, plus a short description of what the image shows |
| PDF | Extracted text, page references, and a short summary |

## 4. Scope

**Included**

- A web page for sending items and viewing the inbox.
- Processing for video links, images, and PDFs.
- A personal inbox with search, item detail, and delete.
- An MCP server so an AI agent can search the inbox, read one item, and delete an item.
- Source links kept with every extracted claim.
- A public GitHub repository, a README with run instructions, and a short demo.
- Hosting sufficient for the owner and a few testers.

**Deferred until after 26 January**

- An Instagram account that receives reels by DM.
- Telegram or WhatsApp intake.
- Public signup, payments, and a mobile app.
- Shared team inboxes.
- Automatic actions taken from a saved item, such as cloning a repository without the person asking.

## 5. How it works

```mermaid
flowchart LR
  A[Person sends a link, image, or PDF] --> B[Inbox saves the original item]
  B --> C[Extractor pulls text, transcript, and on-screen text]
  C --> D[Item stored with source and summary]
  D --> E[Person asks their AI agent]
  E --> F[MCP server returns matching saved items]
  F --> G[Agent answers and cites the sources]
```

The agent receives the extracted notes and the original source. It treats captions, transcripts, and on-screen text as quoted material from the item.

## 6. Product rules

- The person chooses every item that enters the inbox.
- Every saved item keeps its original link or filename.
- Extracted text is shown as coming from the item. If a value is uncertain, the item says so.
- Captions, transcripts, and page text are stored as data for the agent to read.
- A failed extraction stays visible, with the reason, so the person can retry or delete it.
- Deleting an item removes it from the inbox and from what the agent can read.
- The first release stores items for the owner and invited testers only.

## 7. Success criteria

The project is ready for the 22 January post if all of these are true:

- A public video link, a screenshot, and a PDF can each be saved and opened.
- A coding-style video or screenshot that shows a repository or command name keeps that name in the saved item.
- An AI client can connect through MCP, search the inbox, and read one item.
- The agent's answer includes the source link or filename.
- Deleting an item removes it from search results.
- The repository is public, the README explains how to run the app, and a demo shows the full path from sending an item to asking the agent about it.
- The demo can be repeated without manual repair.
- The LinkedIn and X posts include a demo video or screenshots, the code link, and one thing Devin got wrong and how it was fixed.

## 8. Schedule

| Dates | Outcome |
| --- | --- |
| 29 December – 4 January | Save a video link and show its caption and transcript. |
| 5 – 11 January | Add screenshots and PDFs, including text read from images and sampled video frames. |
| 12 – 18 January | Connect an AI client through MCP. Search, read, and delete work from the agent. |
| 19 – 21 January | Fix failures, write the README, publish the repository, and record the demo. |
| 22 January | Post the build on LinkedIn and X, and submit it to the Devin Project Gallery if the link is available. |
| 23 – 26 January | Submit the same public build to the DevChangeMakers gallery. |
| 29 January | Present the demo at the Devin Community Meetup in Dhaka, including the mistake and the fix. |

Each week ends with a working check of that week's outcome. New features wait until the current check passes.

Each Bot request names one small outcome, the rules to follow, and the check that shows it is done. The check is written before the Bot starts.

## 9. Roles

| Role | Responsibility |
| --- | --- |
| Owner | Approves scope, reviews pull requests, tests the demo, records what Devin got wrong and how it was fixed, writes the public posts, and decides what ships. |
| Product Engineer Bot | Builds the web page, extraction pipeline, inbox storage, and MCP server in separate pull requests. |
| QA Engineer Bot | Tests each pull request in the browser and reports failures with steps and screenshots. |

Start with the Product Engineer and QA Engineer templates. Add other Bots only after the main flow works.

The owner merges changes. Routine build and test checks run in the repository's own continuous integration.

## 10. Risks

| Risk | Response |
| --- | --- |
| A video site blocks download or transcription fails | Keep the original link, mark the item as incomplete, and allow a retry. |
| On-screen text is missed | Sample frames and store the frames' extracted text with the item. |
| Extraction invents a name or command | Show uncertain text separately and keep the source beside the extract. |
| The AI cannot connect | Provide a tested setup path for one client first, then add the others. |
| Scope grows before the demo works | Hold the three input types and the MCP read path as the release boundary. |
| The 22 January post is late because the demo is saved for 26 January | Finish the public repository, README, and demo by 21 January. |
| A Bot pull request looks finished and is wrong | Run the app, check the tests, and read the diff before merging. |

## 11. Deliverables

- The Simple Inbox web app.
- The MCP server for searching and reading the inbox.
- A public repository with setup instructions.
- A short demo: send one item of each type, ask the agent about one of them, and show the cited source.
- A review note: one thing Devin got wrong, how it was caught, and how it was fixed.
- LinkedIn and X posts by 22 January 2027, tagging Shahriyar Al Mustakim Mitul and Zaynul Abedin Miah, with the demo, the code link, and that review note.
- A Devin Project Gallery submission by 22 January 2027, once the gallery link is published.
- A DevChangeMakers submission pack: repository link, README, demo link or video, and a plain description of what the app does.
- A short show-and-tell for the 29 January meetup.

## 12. Event notes

These notes come from the Devin Bots Cowork Dhaka follow-up email of 27 December 2026 and the event slides.

- The follow-up asks for something small built with Devin, posted on LinkedIn and X by 22 January 2027.
- The slides list a Devin Project Gallery deadline of 22 January 2027. The gallery link was still to be shared.
- The 29 January Devin Community Meetup in Dhaka includes a show and tell of what Cowork participants built, including one thing Devin got wrong and how they caught it.
- Devin Bots are part of the Max plan. The Cowork slides say not to buy a plan for the event.

## 13. Approval

This charter is approved when the owner confirms the name, the 22 January post, the 26 January gallery scope, and the decision to defer Instagram DM intake.
