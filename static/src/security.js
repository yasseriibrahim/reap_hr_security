/** @odoo-module **/
import { Component, useRef, useState, onMounted } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { Dialog } from "@web/core/dialog/dialog";
import { rpc } from "@web/core/network/rpc";
import { user } from "@web/core/user";
import { session } from "@web/session";
import { FormController } from "@web/views/form/form_controller";
import { WebClient } from "@web/webclient/webclient";
import { patch } from "@web/core/utils/patch";
import { useService } from "@web/core/utils/hooks";

class Verify extends Component {
    static template = "reap_hr_security.Verify";
    static components = { Dialog };
    static props = { close: Function, operation: String, ids: Array, label: String, done: Function };

    setup() {
        this.secret = useRef("secret");
        this.confirmation = useRef("confirmation");
        this.accepted = useRef("accepted");
        this.rejection = useRef("rejection");
        this.state = useState({ busy: false, error: "" });
        onMounted(() => this.secret.el.focus());
    }

    cancel() {
        if (this.props.operation === "enroll") {
            window.location.assign("/web/session/logout");
        } else {
            this.props.close();
        }
    }

    async submit() {
        if (this.state.busy) return;
        this.state.busy = true;
        const body = new URLSearchParams({
            csrf_token: odoo.csrf_token,
            companies: JSON.stringify(user.context.allowed_company_ids),
            operation: this.props.operation,
            ids: JSON.stringify(this.props.ids),
            label: this.props.label,
            password: this.secret.el.value,
            confirmation: this.confirmation.el?.value || "",
            accepted: this.accepted.el?.checked ? "yes" : "",
            rejection: this.rejection.el?.value || "",
        });
        this.secret.el.value = "";
        if (this.confirmation.el) this.confirmation.el.value = "";
        try {
            const response = await fetch("/reap/hr/verify", { method: "POST", body, cache: "no-store" });
            if (!response.ok) throw new Error();
            let result;
            const type = response.headers.get("Content-Type") || "";
            if (type.includes("application/json")) {
                result = await response.json();
                if (result.error) {
                    this.state.error = result.error;
                    return;
                }
            } else if (["pdf", "word"].includes(this.props.operation) && !type.includes("text/html")) {
                const url = URL.createObjectURL(await response.blob());
                const link = document.createElement("a");
                link.href = url;
                link.download = this.props.operation === "pdf" ? "Employee Contract.pdf" : "Employee Contract.doc";
                link.click();
                setTimeout(() => URL.revokeObjectURL(url), 30000);
            } else {
                throw new Error();
            }
            this.props.done(result?.action || true);
            this.props.close();
        } catch {
            this.state.error = "The operation could not be verified. Check your session and try again.";
        } finally {
            this.state.busy = false;
        }
    }
}

function prompt(dialog, params) {
    return new Promise((resolve) => {
        let completed = false;
        dialog.add(Verify, {
            ...params,
            done(value) {
                completed = true;
                resolve(value);
            },
        }, { onClose() {
            if (!completed) resolve(false);
        } });
    });
}

registry.category("actions").add("reap_hr_security.verify", async (env, action) => {
    const result = await prompt(env.services.dialog, action.params);
    if (result && result !== true) return result;
});

if (session.reap_hr_controller) {
    patch(FormController.prototype, {
        async onWillSaveRecord(record, changes) {
            const result = await super.onWillSaveRecord(...arguments);
            if (result === false || record.resModel !== "res.users") {
                return result;
            }
            const keys = ["group_ids", "reap_payroll_company_ids", "reap_petty_company_ids"];
            if (record.resId && !keys.some((key) => key in changes)) return result;
            const values = {};
            for (const key of [...keys, "company_ids", "company_id", "login"]) {
                if (key in changes) values[key] = changes[key];
            }
            const ids = record.resId ? [record.resId] : [];
            const label = await this.orm.call("res.users", "reap_group_preview", [ids, values], {
                context: record.context,
            });
            return label ? prompt(this.dialogService, { operation: "groups", ids, label }) : result;
        },
    });

    let pending;
    function unlock(dialog) {
        if (!pending) {
            pending = prompt(dialog, {
                operation: session.reap_hr_enroll ? "enroll" : "unlock",
                label: user.name, ids: [],
            }).then((ok) => {
                if (ok) session.reap_hr_enroll = false;
                return ok;
            }).finally(() => { pending = undefined; });
        }
        return pending;
    }

    patch(WebClient.prototype, {
        async loadRouterState() {
            // Odoo closes existing dialogs when mounting an action. Wait for
            // first-time enrollment before opening the initial application.
            while (session.reap_hr_enroll) {
                await unlock(this.hrSecurityDialog);
            }
            return super.loadRouterState(...arguments);
        },

        setup() {
            super.setup(...arguments);
            const dialog = useService("dialog");
            this.hrSecurityDialog = dialog;
            onMounted(() => {
                const original = rpc._rpc;
                rpc._rpc = function (url, params, settings) {
                    const call = original.call(this, url, params, settings);
                    if (!url.startsWith("/web/dataset/")) return call;
                    const guarded = call.catch(async (error) => {
                        // Only retry when the server rejected the call before dispatch.
                        if (error.data?.message !== "REAP_HR_UNLOCK_REQUIRED" || !(await unlock(dialog))) {
                            throw error;
                        }
                        return original.call(this, url, params, settings);
                    });
                    guarded.abort = call.abort?.bind(call);
                    return guarded;
                };
            });
        },
    });
}
