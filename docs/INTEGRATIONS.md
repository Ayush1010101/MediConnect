# Integration setup

For a clone with `backend/.env` supplied by the project owner, follow the [local setup guide](../README.md#run-a-fresh-clone-locally) and go straight to the [live testing checklist](#live-testing-checklist). The settings below are for configuring or troubleshooting an integration. Restart FastAPI after changing its environment.

## Email verification

Generate an `OTP_SECRET` and put it in the backend environment. The backend requires at least 32 bytes.

```sh
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Patients and doctors verify their email before using protected features. On the verification page, select **Change** to correct the email address. Codes expire after 10 minutes and can be resent after one minute. Password reset uses the verified email on the account. Guest bookings also use email codes.

### Gmail SMTP for local use

1. Enable 2-Step Verification and create a Google App Password for the sending Gmail account. [Google App Password instructions](https://support.google.com/accounts/answer/185833)
2. Set `OTP_EMAIL_PROVIDER=smtp`, `SMTP_HOST=smtp.gmail.com` and `SMTP_PORT=587`.
3. Set `SMTP_USERNAME` to the full Gmail address and `SMTP_PASSWORD` to the App Password with display spaces removed. If you set `OTP_EMAIL_FROM`, use the same Gmail address, for example `MediConnect <sender@gmail.com>`.
4. Restart the backend and request a code from the verification page.

If the request fails with SMTP 535, check that the App Password belongs to the account in `SMTP_USERNAME`. If the request succeeds, check the address on the page and the recipient's spam folder. [Gmail SMTP errors](https://support.google.com/mail/answer/3726730)

### Resend over HTTPS

MediConnect uses the [Resend HTTPS API](https://resend.com/docs/api-reference/emails/send-email) for account verification, guest booking codes, password resets and enabled notification emails on Render. The backend detects [Render's built-in `RENDER=true` variable](https://render.com/docs/environment-variables) and ignores the local SMTP selection because [Render Free blocks SMTP ports](https://render.com/docs/free#other-limitations).

1. [Verify your sending domain](https://resend.com/domains) in Resend. The [resend.dev test sender](https://resend.com/docs/knowledge-base/403-error-resend-dev-domain) can only email your own Resend account.
2. Create a [Resend API key](https://resend.com/api-keys) with sending access to that domain.
3. In the Render service's **Environment** page, set the following backend variables. Keep secrets out of Git and the frontend.

| Variable | Value |
| --- | --- |
| `RESEND_API_KEY` | The sending key from Resend |
| `OTP_EMAIL_FROM` | `MediConnect <otp@yourdomain.com>` with your verified domain |
| `OTP_EMAIL_PROVIDER` | `resend` (already set in `render.yaml`) |
| `OTP_SECRET` | A stable random secret of at least 32 bytes. The Blueprint generates one for a new service. For a manual deployment, use the command above. |

4. Save and redeploy. Check startup logs for missing settings. Request a code from the verification page, check the delivery status in Resend, then enter the code in MediConnect. For a 403 response, check the API key's domain permissions and sender address.

For local Resend testing, set the same variables in `backend/.env` and restart FastAPI. Replace any Gmail sender address with the verified Resend sender.

## Checkout, refunds and video visits

- Use a matching Razorpay key and secret (test for development, live for real payments) as `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`. Enable automatic capture. To receive `payment.captured` events, configure a public HTTPS webhook at `/api/v1/payments/razorpay/webhook` and set its signing secret as `RAZORPAY_WEBHOOK_SECRET`. [Razorpay integration guidance](https://razorpay.com/security/checklist/)
- A checkout holds its slot for up to 15 minutes. The backend can reconcile captured payments after the browser closes. Guest checkout uses the same payment settings and is available for eligible slots in the next 24 hours.
- A patient or guest cancellation deducts 0% at least 24 hours ahead, 25% from 2 hours to under 24 hours, and 50% under 2 hours. Doctor and admin cancellations refund the full captured payment. The admin panel lists refunds that require review.
- Registered-patient video appointments can use a Google Meet event organized by the assigned doctor. Urgent guest bookings and older Jitsi appointments use the demo room. The appointment page opens its join action 15 minutes before the visit and closes it 30 minutes after it finishes.

### Google Meet for registered video appointments

1. In Google Cloud, enable the Google Calendar API and create a **Web application** OAuth client. Configure your consent screen and register the exact `GOOGLE_CALENDAR_REDIRECT_URI`. For local Vite, use `http://localhost:5173/api/v1/doctor/google-calendar/callback` and open the app at `http://localhost:5173`. For Render, use the deployed HTTPS origin with the same path. If the OAuth app is in Testing, add the doctor’s Google account as a test user. Google’s external Testing refresh tokens expire after seven days when Calendar scopes are requested. [Google OAuth setup](https://developers.google.com/identity/protocols/oauth2/web-server) · [Token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)
2. Apply MongoDB schema version 11. Set `GOOGLE_CALENDAR_CLIENT_ID`, `GOOGLE_CALENDAR_CLIENT_SECRET`, `GOOGLE_CALENDAR_REDIRECT_URI`, and `GOOGLE_CALENDAR_TOKEN_KEY` in the backend environment or Render secrets. Generate the token encryption key with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and retain it across restarts.
3. Configure the existing email provider, set `NOTIFICATION_EMAIL_ENABLED=1` and `GOOGLE_MEET_ENABLED=1`, and restart the backend. Keep the Calendar and email settings configured while pending meetings and emails are being processed.
4. As the doctor, open **My practice → Availability → Connect Google Calendar**, approve Calendar access, and add a video slot. As a verified patient, book the slot and finish test checkout. Confirm both notification panels and both MediConnect emails contain the same Meet link. The patient also receives Google’s Calendar invitation. Join as the patient and as the doctor using the connected organizer account. [Google Meet admission rules](https://support.google.com/meet/answer/9302870)

If Google access is revoked, reconnect the doctor’s original organizer account from **Availability** so waiting Calendar jobs can resume. Check application logs for failed meeting creation or cancellation using the appointment ID. A Meet link already sent by email follows Google’s expiration and admission rules. [Google Meet codes](https://support.google.com/meet/answer/10710509)

## Doctor registration and notifications

Doctor applicants can search the public NMC Indian Medical Register during signup. The backend rechecks a confirmed match. Unmatched or unavailable lookups go to admin review after contact verification. The public lookup is best effort. [Indian Medical Register](https://nmc.org.in/information-desk/indian-medical-register)

Appointment, refund and application updates appear under the notification bell. Set `NOTIFICATION_EMAIL_ENABLED=1` to also queue email for new notices addressed to verified accounts. The notification worker uses the same email provider as OTP delivery.

## Previous prescriptions

Registered patients can optionally attach up to three JPEG, PNG or WebP photos of a previous prescription, up to 8 MiB each. The assigned doctor can view them after confirmation. The transcription links to source pages for review. Use fictional prescriptions when testing locally.

| Variable | Purpose |
| --- | --- |
| `PRESCRIPTIONS_ENABLED` | Set to `1` to allow uploads. |
| `PRESCRIPTION_DOCTOR_IDS` | Comma-separated IDs of eligible published doctors. |
| `PRESCRIPTION_TEST_MODE` | Set to `1` with `APP_ENV=development` to allow selected fictional demo doctors. |
| `PRESCRIPTION_RETENTION_DAYS` and `PRESCRIPTION_AUDIT_RETENTION_DAYS` | Retention periods for attachments and audit metadata. |
| `PRESCRIPTION_AI_PROVIDER` | Use `gemini` for the Gemini Developer API or `vertex` for Google Cloud. |
| `GEMINI_API_KEY` and `GEMINI_MODEL` | Google AI Studio key and model. The example uses `gemini-3.5-flash-lite`. |
| `PRESCRIPTION_GOOGLE_PROJECT` | Vertex AI project with Application Default Credentials and provisioned throughput in `asia-south1`. |

Apply the [MongoDB schema](DATABASE.md#audit-and-setup) before deploying with uploads enabled. Keep provider configuration in place when disabling uploads so the worker continues to purge expired records. Review provider terms, access, consent and retention before enabling uploads for any real patient data. [Gemini API terms](https://ai.google.dev/gemini-api/terms)

For a local demo with a seeded doctor, get that doctor's numeric ID from [the doctor API](http://localhost:8000/api/v1/doctors). Put the ID in `PRESCRIPTION_DOCTOR_IDS`, set `PRESCRIPTIONS_ENABLED=1` and `PRESCRIPTION_TEST_MODE=1`, and choose positive retention values such as `7` and `30` for attachments and audit records. Set `PRESCRIPTION_AI_PROVIDER=gemini` and your API key, then restart the backend. [Google AI Studio API keys](https://aistudio.google.com/app/apikey)

To run the opt-in Gemini check, set `RUN_GEMINI_LIVE_TESTS=1` in the terminal and run `python -m pytest -q tests/test_flows.py -k live_gemini` from `backend/` with the virtual environment active. It sends a fictional prescription through the configured Google account and may consume API quota. Clear the flag after the check.

## Live testing checklist

1. **Atlas and admin.** Open `/api/v1/health` and sign in with the demo admin account. Confirm the doctor directory shows published demo doctors and future slots. Seed demo data if the database is empty.
2. **Email OTP.** Register a patient using an inbox you control. Request and enter the email code, then confirm the dashboard opens. Sign out and use **Forgot password?** with the verified email to exercise the recovery code.
3. **Doctor application and availability.** Register a test doctor with a separate email, verify that email, and review the application in the admin panel if it needs approval. Sign in as the doctor and create clinic and online slots.
4. **Checkout, cancellations and refunds.** Book a published doctor's slot as the patient and pay using the Razorpay Test Mode checkout. Check confirmation in both dashboards and the Razorpay test orders. Cancel a separate paid future appointment and check the refund status in the app and the Razorpay test dashboard. Test Mode uses simulated payments.
5. **Guest booking and recovery.** Create a slot within the next 24 hours. Use **Book an urgent appointment**, verify an email address and complete test checkout. In a separate browser session, use **Manage a guest booking** and verify the same address again.
6. **Video, completion and reviews.** Follow the Google Meet setup above and book an online visit close enough to enter its join window. Open the video room as both participants. Complete the appointment as the doctor when eligible, then leave a review as the patient.
7. **Notification emails and prescriptions.** With notification email enabled, book another visit as a registered patient and attach a fictional prescription during checkout with an eligible doctor. After confirmation, check the bell and recipient's inbox for the booking notice. Verify the transcription and source-photo links when the worker finishes.
8. **Admin operations.** In the admin panel, check the reporting period, appointments and test transactions. Use a disposable account to test suspension and reactivation and confirm the account can sign in again after reactivation.

## Hosted preview

1. In Render, create a Blueprint from this repository and select the branch containing `render.yaml`. The Dockerfile builds the frontend and serves it with the FastAPI backend from the same URL.
2. Set `MONGODB_URI` to your hosted Atlas connection string. Give its database user read and write access to the database named by `MONGODB_DB_NAME`, which defaults to `mediconnect`. In Atlas Network Access, allow the outbound IP ranges shown under **Connect → Outbound** for the Render service. The `/api/v1/health` check requires a working database connection and index creation. [Render Atlas setup](https://render.com/docs/connect-to-mongodb-atlas)
3. Fill in the Resend and Razorpay variables prompted by the Blueprint. For an existing service, enter any missing values under **Environment** and apply the [current MongoDB schema](DATABASE.md#audit-and-setup). Render generates `OTP_SECRET` and selects Resend for email verification. In Razorpay Test Mode, enable automatic capture and register the deployed URL plus `/api/v1/payments/razorpay/webhook` for `payment.captured` events. [Render Blueprint environment variables](https://render.com/docs/blueprint-spec#setting-environment-variables)
4. For a fresh database, run `python seed.py` from `backend/` with the hosted database connection and `SEED_ADMIN_EMAIL` and `SEED_ADMIN_PASSWORD` set locally. This creates the first administrator. Use a separate database for local development and enable demo seeding only if the hosted preview needs fictional accounts and slots.
5. After deployment, open `/` and confirm `/api/v1/health` returns `{"status":"ok"}`. Run the applicable checks above to verify the configured providers.

Set `NOTIFICATION_EMAIL_ENABLED=1` in Render if you want email copies of in-app notices. To enable prescription uploads with Gemini, apply the [MongoDB schema](DATABASE.md#audit-and-setup) and set `GEMINI_API_KEY`, `PRESCRIPTIONS_ENABLED=1`, `PRESCRIPTION_DOCTOR_IDS`, `PRESCRIPTION_RETENTION_DAYS` and `PRESCRIPTION_AUDIT_RETENTION_DAYS` on the service. The doctor IDs must refer to eligible published doctors in the hosted database.

Render's free service sleeps after 15 minutes without inbound traffic. Payment reconciliation, prescription processing, Google Meet creation and notification email workers pause while the service sleeps. [Render free service limits](https://render.com/docs/free)
