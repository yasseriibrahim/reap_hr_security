/** @odoo-module **/
import "@web/webclient/res_user_group_ids_field/res_user_group_ids_field";
import "@web/webclient/res_user_group_ids_field/res_user_group_ids_privilege_field";
import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";
import { Many2OneField } from "@web/views/fields/many2one/many2one_field";

// The access widget renders its own virtual record. Bind the selector to the real user.
const fields = registry.category("fields");
const Groups = fields.get("res_user_group_ids").component;
const Privilege = fields.get("res_user_group_ids_privilege").component;
patch(Groups.prototype, {
    setup() {
        super.setup();
        if (this.props.record.resModel === "res.users" && this.props.name === "group_ids") {
            this.info.gmUser = this.props.record;
        }
    },
});
Privilege.components = { ...Privilege.components, Many2OneField };
patch(Privilege.prototype, {
    get gmUser() {
        const user = this.env.resUserGroupsInfo.gmUser;
        const id = user?.data.x_gm_group_id;
        return id && (this.group?.id === id || this.impliedGroup?.id === id) ? user : null;
    },
});
