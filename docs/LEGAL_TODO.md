# Before the first real customer: legal and operational to-do

None of this is done. Until every item is checked by a lawyer (legal items) or done (operational
items), Uplift may only process synthetic data or data from the team's own test accounts.

## For a lawyer to review

- [ ] **Data processing agreement (DPA)** with each customer (Art. 28 GDPR): Uplift as processor,
      subject matter, duration, types of personal data (Klaviyo profile ids, custom properties
      account_type and business_account_id, event times, order values, feedback text), categories of
      data subjects, instructions, confidentiality, security measures, sub-processor approval,
      assistance with data subject requests, deletion or return at the end, audits.
- [ ] **Privacy policy** for Uplift's own users (the people who sign up): auth emails, workspace
      membership, logs.
- [ ] **Sub-processor list** (currently Supabase, the worker host, Nebius Token Factory) with
      locations and transfer mechanisms. Nebius models are not EU-hosted according to the catalog;
      transfer basis and retention terms must be confirmed.
- [ ] **Deletion on request:** process and time limits for deleting a workspace or a single data
      subject's data. Today `delete_workspace` removes all rows and Vault secrets of a workspace;
      deleting one person is possible only by re-syncing after the customer deletes them in
      Klaviyo (Uplift keeps no row-level data). Uploads left in storage when no run happened must be
      deleted with the storage API: add this to the deletion process.
- [ ] **Klaviyo terms:** confirm that the Klaviyo API terms allow this use of customer-provided
      private keys, and what changes with a public OAuth app (phase 2).
- [ ] Records of processing (Art. 30) and whether a DPIA is needed (profiling for segments).
- [ ] Wording shown to users when they connect Klaviyo (which data is read, why, retention).

## Operational

- [ ] **Move the worker to a cloud host before the first real customer.** Today it runs on a
      developer's Mac. Dockerfile and `fly.toml` (Fly.io, Frankfurt) are ready; see the README.
      Update the sub-processor list when this happens.
- [ ] Apply the migrations to production and update the Lovable app (sign-in, workspace switcher,
      data source panel, Sync button). The Demo is read-only after the migration, so the current
      anonymous Approve and Pause buttons stop working until sign-in exists.
- [ ] Confirm on a live Klaviyo account (probe script) that `$message` and `$variation` are present
      on Received Email events.
- [ ] Monitoring and alerting for failed jobs; a contact for security incidents (Art. 33: 72 hours).
- [ ] Supabase: enable MFA for the team, review auth settings (magic link only, rate limits).
