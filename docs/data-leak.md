# If customer data leaks

A leak means that someone saw, took or lost names, mobile numbers, pay or bills that were not theirs. A lost laptop with a backup counts too. **If you are not sure, treat it as a leak.** Start a clock the moment you notice it.

| Until | What | Who |
|---|---|---|
| At once | Stop it, and keep the traces (below) | You |
| 6 hours | Report to CERT-In, the government's office for computer security. Its form and current address are on cert-in.org.in | You |
| 24 hours | Tell every restaurant concerned | You |
| Without delay | Tell the guests and staff concerned, and send a first short notice to the Data Protection Board | Each restaurant. Help them with the text and the list |
| 72 hours | The full report to the Data Protection Board: causes, effects, what was done, who was told | Each restaurant, with your facts |

The duties towards the Board and the people concerned start on 13 May 2027. The 6 hours for CERT-In have applied since 2022. This is my reading of public summaries, not legal advice: **let your lawyer check this page before the first real customer.**

## 1. Stop it

Do only what fits.

- **Someone is signed in who should not be:** in the Back office, take the access away under Staff, or remove the device under Settings, Devices and printers. Both work at once.
- **A key got out:** make a new one where it comes from, put it into Render under Environment, and delete the old one there.

  | Key | Where to make a new one |
  |---|---|
  | Database | Supabase, Database, Settings: new password. Then `.\kosh prepare-online` writes the new values for Render |
  | Photos | Supabase, Project Settings, API Keys |
  | Payments | Razorpay, Account & Settings, API keys, and Webhooks |
  | Gemini | aistudio.google.com |
  | `KOSH_PROXY_SECRET` | A new long random text, the same on Render and Vercel |

- **You do not know how they got in:** on Render, open the service `kosh-api` and press "Suspend". The tills go on billing without it and send everything later.

## 2. Keep the traces

Do this before you clean up anything.

1. Run `.\kosh backup-online`. It saves the data as it is now, with the list of who did what.
2. Save the logs of Render (service `kosh-api`, Logs) and of Vercel as files. Both delete them after a short time.
3. Write down when you noticed it, how, and what you did, with the time of each step.

## 3. Find out who is concerned

- Which restaurants? Every record belongs to exactly one.
- Which people, and what about them: names, numbers, birthdays, bills, pay?
- Since when, and is it over?

"Who did what" in the Back office shows new and removed devices, access that was given, new PINs, exported pay and removed customers.

## 4. Tell the restaurants

> On [date, time] we noticed that [what happened]. It concerns [which data] of about [number] of your guests or staff. We stopped it at [time] by [what you did]. What you need to do now: tell these people and the Data Protection Board. We send you the list and a text for it. Questions: [your name and number].

Say only what you know. Write again as soon as you know more.

## 5. Afterwards

Write down the cause, and add an automatic test that would have caught it. Then check [security](security.md) again.
