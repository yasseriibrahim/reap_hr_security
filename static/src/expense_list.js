/** @odoo-module **/

import { ExpenseListController } from "@hr_expense/views/list";
import { patch } from "@web/core/utils/patch";

patch(ExpenseListController.prototype, {
    displaySubmit() {
        const selected = this.model.root.selection;
        return selected.length > 0 && selected.every(({ data }) => data.reap_can_submit);
    },

    displayApprove() {
        const selected = this.model.root.selection;
        return selected.length > 0 && selected.every(({ data }) => data.can_approve);
    },
});
