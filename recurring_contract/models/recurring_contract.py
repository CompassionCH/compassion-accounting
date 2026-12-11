##############################################################################
#
#    Copyright (C) 2014-2023 Compassion CH (http://www.compassion.ch)
#    Releasing children from poverty in Jesus' name
#    @author: Emanuel Cino <ecino@compassion.ch>
#
#    The licence is in the file __manifest__.py
#
##############################################################################
import logging
from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html_escape as escape

_logger = logging.getLogger(__name__)


class RecurringContract(models.Model):
    """A contract to perform recurring invoicing to a partner"""

    _name = "recurring.contract"
    _description = "Recurring contract"
    _inherit = ["mail.thread", "mail.activity.mixin", "utm.mixin"]
    _rec_name = "reference"
    _order = "create_date desc"

    ##########################################################################
    #                                 FIELDS                                 #
    ##########################################################################

    reference = fields.Char(
        default="/",
        required=True,
        copy=False,
    )
    start_date = fields.Datetime(
        copy=False,
        tracking=True,
    )
    end_date = fields.Datetime(
        tracking=True,
        copy=False,
    )
    end_reason_id = fields.Many2one(
        "recurring.contract.end.reason",
        "End reason",
        copy=False,
        ondelete="restrict",
    )
    last_paid_invoice_date = fields.Date(compute="_compute_last_paid_invoice")
    partner_id = fields.Many2one(
        "res.partner",
        "Partner",
        required=True,
        ondelete="restrict",
        index=True,
    )
    group_id = fields.Many2one(
        "recurring.contract.group",
        "Payment Options",
        required=True,
        ondelete="restrict",
        tracking=True,
        index=True,
    )
    invoice_line_ids = fields.One2many(
        "account.move.line",
        "contract_id",
        "Related invoice lines",
        copy=False,
    )
    # Drives invoice generation and the write cascade, which reset invoices to
    # draft: keep it restricted to invoices without any payment reconciled.
    # For display, use _get_open_invoices() instead.
    open_invoice_ids = fields.Many2many(
        "account.move", string="Open invoices", compute="_compute_invoices"
    )
    contract_line_ids = fields.One2many(
        "recurring.contract.line",
        "contract_id",
        "Contract lines",
        tracking=True,
        copy=True,
        readonly=False,
    )
    product_ids = fields.Many2many(
        "product.product",
        "Contract products",
        compute="_compute_contract_products",
    )
    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("waiting", "Waiting Payment"),
            ("active", "Active"),
            ("terminated", "Terminated"),
            ("cancelled", "Cancelled"),
        ],
        default="draft",
        tracking=True,
        copy=False,
        index=True,
    )
    total_amount = fields.Float(
        "Total", compute="_compute_total_amount", tracking=True, store=True
    )
    payment_mode_id = fields.Many2one(
        "account.payment.mode",
        string="Payment mode",
        related="group_id.payment_mode_id",
        readonly=True,
        store=True,
    )
    nb_invoices = fields.Integer(compute="_compute_invoices")
    activation_date = fields.Datetime(copy=False)
    company_id = fields.Many2one(related="group_id.company_id", store=True)
    country_id = fields.Many2one(
        "res.country",
        "Country",
        compute="_compute_country",
        precompute=True,
        required=True,
        store=True,
        index=True,
    )
    pricelist_id = fields.Many2one(
        related="group_id.pricelist_id",
        store=True,
        index=True,
    )
    currency_id = fields.Many2one(related="group_id.currency_id")
    comment = fields.Text()
    due_invoice_ids = fields.Many2many(
        "account.move",
        string="Late invoices",
        compute="_compute_due_invoices",
        store=True,
        check_company=True,
    )
    amount_due = fields.Integer(compute="_compute_due_invoices", store=True)
    months_due = fields.Integer(
        compute="_compute_due_invoices",
        store=True,
        help="Number of unpaid months (in the past)",
    )
    last_months_due_computed_at = fields.Datetime(
        store=True, compute="_compute_due_invoices"
    )
    period_paid = fields.Boolean(
        compute="_compute_period_paid",
        help="Tells if the advance billing period is already paid",
    )
    months_paid = fields.Integer(
        compute="_compute_months_paid",
        help="Number indicating up to which month the contract is paid "
        "(<1=prev. year,1=Jan,12=December,>12=next year)",
    )
    missing_invoices = fields.Boolean(
        compute="_compute_missing_invoices",
        help="Tells if invoices have not been generated yet",
        store=True,
    )

    _sql_constraints = [
        ("unique_ref", "unique(reference)", "Reference must be unique!"),
    ]

    ##########################################################################
    #                             FIELDS METHODS                             #
    ##########################################################################
    @api.onchange("group_id")
    def on_change_block_inv(self):
        # Define if the invoices should temporarily be suspended
        today = fields.Date.today()
        param_string = f"recurring_contract.invoice_block_day_{self.company_id.id}"
        param_string_gen = (
            f"recurring_contract.do_generate_curr_month_{self.company_id.id}"
        )
        day_block_inv = int(
            self.env["ir.config_parameter"].sudo().get_param(param_string, 31)
        )
        do_gen_curr_month = (
            self.env["ir.config_parameter"].sudo().get_param(param_string_gen, False)
            == "True"
        )
        if today.day > day_block_inv:
            new_date = (today + relativedelta(months=1)).replace(
                day=1 if do_gen_curr_month else day_block_inv
            )
            self.group_id.write({"invoice_suspended_until": new_date})

    @api.depends(
        "invoice_line_ids",
        "invoice_line_ids.payment_state",
        "invoice_line_ids.parent_state",
    )
    def _compute_invoices(self):
        for contract in self:
            contract.open_invoice_ids = contract.mapped(
                "invoice_line_ids.move_id"
            ).filtered(lambda i: i.payment_state == "not_paid" and i.state != "cancel")
            contract.nb_invoices = len(contract._get_open_invoices())

    def _get_open_invoices(self):
        """Invoices displayed by the "Open invoices" stat button.

        The stat button counter and the list opened by the button must always
        show the same records, so both go through this method. Override it to
        add or remove invoices from the button, never nb_invoices alone.
        """
        return self.mapped("invoice_line_ids.move_id")._filter_open_invoices()

    @api.depends(
        "contract_line_ids", "contract_line_ids.amount", "contract_line_ids.quantity"
    )
    def _compute_total_amount(self):
        for contract in self:
            contract.total_amount = sum(
                [line.subtotal for line in contract.contract_line_ids]
            )

    def _compute_last_paid_invoice(self):
        for contract in self:
            contract.last_paid_invoice_date = max(
                [
                    invl.move_id.invoice_date
                    for invl in contract.invoice_line_ids
                    if invl.move_id.payment_state == "paid"
                ]
                or [False]
            )

    @api.depends("invoice_line_ids", "invoice_line_ids.payment_state")
    def _compute_due_invoices(self):
        now = fields.Datetime.now()
        for contract in self:
            due_invoices = contract._filter_due_invoices()
            contract.due_invoice_ids = due_invoices
            contract.amount_due = int(
                sum(
                    due_invoices.mapped("line_ids")
                    .filtered(lambda mvl, c=contract: mvl.contract_id.id == c.id)
                    .mapped("price_total")
                )
            )
            months = set()
            for invoice in due_invoices:
                idate = invoice.invoice_date_due
                months.add((idate.month, idate.year))
            contract.months_due = len(months)
            contract.last_months_due_computed_at = now

    def _filter_due_invoices(self):
        # Use SQL for better performance
        this_month = date.today().replace(day=1)
        self.env.cr.execute(
            """
            SELECT move_id
            FROM account_move_line
            WHERE contract_id = ANY(%s) AND payment_state != 'paid'
            AND parent_state = 'posted' AND due_date < %s;
        """,
            [self.ids, fields.Date.to_string(this_month)],
        )
        move_ids = [r[0] for r in self.env.cr.fetchall()]
        moves = self.env["account.move"]
        if move_ids:
            moves = moves.browse(move_ids)
        return moves

    def _compute_period_paid(self):
        for contract in self:
            today = date.today()
            current_billing_year = today.year

            advance_billing = contract.group_id.advance_billing_months
            to_pay_period = min(today.month + advance_billing, 12)

            if today.month == 12 and today.day >= 15:
                current_billing_year += 1
                to_pay_period -= 11

            months_to_pay = len(
                list(
                    contract.open_invoice_ids.filtered(
                        lambda invoice,
                        period=to_pay_period,
                        year=current_billing_year: invoice.invoice_date_due.month
                        <= period
                        and invoice.invoice_date_due.year == year
                    )
                )
            )

            contract.period_paid = months_to_pay == 0

    def _compute_months_paid(self):
        """This is a query returning the number of months paid for the current year."""
        self._cr.execute(
            """
            SELECT contract_id,
            COUNT(DISTINCT EXTRACT(month FROM due_date)) AS paid_month
            FROM account_move_line
            WHERE payment_state = 'paid'
            AND contract_id = ANY(%s)
            AND EXTRACT(year FROM due_date) = EXTRACT(year FROM CURRENT_DATE)
            GROUP BY contract_id
            """,
            (self.ids,),
        )
        res = self._cr.dictfetchall()
        dict_contract_id_paidmonth = {
            row["contract_id"]: row["paid_month"] or 0 for row in res
        }
        for contract in self:
            contract.months_paid = dict_contract_id_paidmonth.get(contract.id)

    @api.depends("invoice_line_ids", "state", "group_id.invoice_suspended_until")
    def _compute_missing_invoices(self):
        query = """
            SELECT COUNT(*)
            FROM account_move_line
            WHERE contract_id = %s AND product_id = ANY(%s)
            AND due_date BETWEEN COALESCE(%s, NOW()) AND NOW() + INTERVAL '%s MONTHS'
        """
        for contract in self:
            if contract.state in ("waiting", "active"):
                group = contract.group_id
                self.env.cr.execute(
                    query,
                    [
                        contract.id,
                        contract.mapped("contract_line_ids.product_id").ids,
                        group.invoice_suspended_until or None,
                        group.advance_billing_months,
                    ],
                )
                number_invoices = self.env.cr.fetchone()[0]
                if group.recurring_unit == "month":
                    contract.missing_invoices = number_invoices < (
                        group.advance_billing_months // group.recurring_value
                    )
                else:
                    # This is the yearly case,
                    # there should be at least one invoice per year.
                    contract.missing_invoices = number_invoices == 0
            else:
                contract.missing_invoices = False

    def _compute_contract_products(self):
        for contract in self:
            contract.product_ids = self.mapped("contract_line_ids.product_id")

    @api.depends("partner_id")
    def _compute_country(self):
        for contract in self:
            contract.country_id = contract.partner_id.country_id

    ##########################################################################
    #                              ORM METHODS                               #
    ##########################################################################
    @api.model_create_multi
    def create(self, vals_list):
        """Add a sequence generated ref if none is given"""
        for vals in vals_list:
            if vals.get("reference", "/") == "/":
                vals["reference"] = self.env["ir.sequence"].next_by_code(
                    "recurring.contract.ref"
                )
            if not vals.get("group_id") and vals.get("partner_id"):
                vals["group_id"] = self._default_group(vals["partner_id"]).id
        res = super().create(vals_list)
        return res

    def _default_group(self, partner_id):
        """Billing group to use when none was picked on the contract (T3411).

        Restricted to groups without a payment mode: no collection method was
        chosen here, so we must not attach the contract to an existing
        arrangement (LSV, Permanent Order, ...) the sponsor never agreed to.
        The mode is set later, once it is.
        """
        group_model = self.env["recurring.contract.group"]
        company = self.env.company
        group = group_model.search(
            [
                ("partner_id", "=", partner_id),
                ("company_id", "=", company.id),
                ("payment_mode_id", "=", False),
            ],
            order="id desc",
            limit=1,
        )
        return group or group_model.create(
            {"partner_id": partner_id, "company_id": company.id}
        )

    def write(self, vals):
        """Perform various checks when a contract is modified."""
        res = super().write(vals)

        if "partner_id" in vals:
            self.mapped("group_id").write({"partner_id": vals["partner_id"]})

        self._updt_invoices_rc(vals)

        return res

    def unlink(self):
        if self.filtered("start_date") and not self.env.context.get("force_delete"):
            raise UserError(_("You cannot delete a validated contract."))
        return super().unlink()

    ##########################################################################
    #                             PUBLIC METHODS                             #
    ##########################################################################
    def button_generate_invoices(self):
        return self.mapped("group_id").button_generate_invoices()

    def generate_invoices(self):
        self.mapped("group_id").generate_invoices()

    def cancel_contract_invoices(self):
        self.with_delay_sh(
            "_cancel_invoices",
            channel="root.accounting",
            priority=500,
            identity_key=self._name + ".cancel_contract_invoices." + str(self.ids),
        )

    @api.onchange("partner_id")
    def on_change_partner_id(self):
        """On partner change, we update the group_id. If partner has
        only 1 group, we take it. Else, we take nothing.
        """
        group_ids = self.env["recurring.contract.group"].search(
            [("partner_id", "=", self.partner_id.id)]
        )
        if len(group_ids) == 1:
            self.group_id = group_ids
        else:
            self.group_id = False

    def open_invoices(self):
        self.ensure_one()
        return {
            "name": _("Open invoices"),
            "type": "ir.actions.act_window",
            "view_mode": "list,form",
            "res_model": "account.move",
            "domain": [("id", "in", self._get_open_invoices().ids)],
            "target": "current",
        }

    def contract_draft(self):
        if self.filtered(lambda c: c.state == "active"):
            raise UserError(_("Active contract cannot be put to draft"))
        self.write({"state": "draft"})
        return True

    def contract_waiting(self):
        if self.filtered(lambda c: c.state == "active"):
            raise UserError(_("Active contract cannot be put to waiting"))
        if self.filtered(lambda c: not c.total_amount) and self.type not in (
            "SWP",
            "SC",
        ):
            raise UserError(_("Please configure contract lines"))
        for contract in self:
            vals = {"state": "waiting"}
            if not contract.start_date:
                vals["start_date"] = fields.Datetime.now()
            contract.write(vals)
        self.generate_invoices()
        return True

    def contract_active(self):
        if self.filtered(lambda c: c.state != "waiting"):
            raise UserError(_("Only validated contracts can be activated."))
        self.write(
            {
                "state": "active",
                "activation_date": fields.Datetime.now(),
            }
        )
        return True

    def action_contract_terminate(self, optional_vals=None):
        """
        Action for finishing a contract. It will go in either 'terminated'
        or 'cancelled' state depending on if it was active or not.
        :param optional_vals: values to write on the contracts.
        :return:True
        """
        if optional_vals is None:
            optional_vals = {}
        active_contracts = self.filtered(
            lambda c: c.state not in ["terminated", "cancelled"]
        )
        paid_contracts = active_contracts.filtered("activation_date")
        if paid_contracts:
            paid_contracts._contract_terminated(optional_vals)
        unpaid_contracts = active_contracts - paid_contracts
        if unpaid_contracts:
            unpaid_contracts._contract_cancelled(optional_vals)
        self.cancel_contract_invoices()
        return True

    def _contract_terminated(self, vals):
        now = fields.Datetime.now()
        vals.update({"state": "terminated", "end_date": now})
        return self.write(vals)

    def _contract_cancelled(self, vals):
        now = fields.Datetime.now()
        vals.update({"state": "cancelled", "end_date": now})
        return self.write(vals)

    def action_cancel_draft(self):
        """Set back a cancelled contract to draft state."""
        if self.filtered(lambda c: c.state != "cancelled"):
            raise UserError(_("Only cancelled contracts can be set back to draft."))
        self.write(
            {
                "state": "draft",
                "end_date": False,
                "activation_date": False,
                "start_date": False,
                "end_reason_id": False,
            }
        )
        return True

    def force_activation(self):
        """Used to transition contracts in active state."""
        self.filtered(lambda c: c.state == "draft").contract_waiting()
        self.contract_active()
        return True

    def invoice_paid(self, invoice):
        activatable_contracts = self._activatable_contracts()
        if activatable_contracts:
            activatable_contracts.contract_active()

    def _cancel_invoices(self):
        """Cancel invoices
        This method cancel invoices that are due in the future
        When the sponsor has paid in advance, we cancel the paid
        invoices and let the user decide what to do with the payment.
        Invoices lying in a locked accounting period are left untouched and
        reported on the contract, instead of aborting the whole cleanup.
        """
        if not self:
            return
        _logger.info("clean invoices called.")
        skipped = self.env["account.move"]
        failed = []

        paid_lines, locked = self._split_locked_invoices(
            self._filter_paid_invoices_to_cancel()
        )
        skipped |= locked
        # The paid invoices are cancelled as one block: reconcile_after_clean
        # matches an open payment against the total of the whole re-opened
        # group, so cancelling them one by one would break re-reconciliation.
        try:
            with self.env.cr.savepoint():
                self._cancel_paid_invoices(paid_lines)
        except UserError as error:
            self.env.cache.invalidate()
            failed.append((paid_lines.mapped("move_id"), error))

        open_lines, locked = self._split_locked_invoices(
            self._filter_open_invoices_to_cancel()
        )
        skipped |= locked
        failed += self._cancel_open_invoices(open_lines)

        self._report_uncancelled_invoices(skipped, failed)

    def _split_locked_invoices(self, invoice_lines):
        """Split invoice lines between the ones we may modify and the moves
        lying in a locked accounting period, which Odoo refuses to touch."""
        locked = invoice_lines.mapped("move_id").filtered(
            lambda move: move.date
            <= move.company_id._get_user_fiscal_lock_date(move.journal_id)
        )
        return (
            invoice_lines.filtered(lambda line: line.move_id not in locked),
            locked,
        )

    def _cancel_paid_invoices(self, inv_lines_paid):
        # Unreconcile only the invoices being cancelled: their reconciliation
        # group can also hold invoices of other contracts and of locked periods.
        inv_lines_paid.mapped("move_id.line_ids").filtered(
            "reconciled"
        ).remove_move_reconcile()
        paid_invoices = inv_lines_paid.mapped("move_id")
        paid_invoices.button_draft()
        for inv in paid_invoices:
            inv.write(
                {
                    "invoice_line_ids": [
                        (2, invl.id)
                        for invl in inv_lines_paid.exists()
                        if invl.move_id == inv
                    ]
                }
            )
            if len(inv.line_ids) == 0:
                inv.button_cancel()
                paid_invoices -= inv
        paid_invoices.action_post()
        paid_invoices.with_company(self[0].company_id.id).reconcile_after_clean()

    def _cancel_open_invoices(self, invoices_lines):
        """Cancel each open invoice on its own, so that a single invoice Odoo
        refuses to touch does not keep the others from being cancelled.
        :return: list of (<account.move>, error) that could not be cancelled
        """
        failed = []
        invoices = invoices_lines.mapped("move_id")
        # Group before cancelling anything: reading move_id later would raise
        # MissingError on the lines deleted in a previous iteration.
        lines_per_invoice = [
            (
                invoice,
                invoices_lines.filtered(lambda invl, i=invoice: invl.move_id == i),
            )
            for invoice in invoices
        ]
        for invoice, lines in lines_per_invoice:
            try:
                with self.env.cr.savepoint():
                    self._cancel_open_invoice(invoice, lines)
            except UserError as error:
                self.env.cache.invalidate()
                failed.append((invoice, error))
        _logger.info(str(len(invoices) - len(failed)) + " invoices cleaned.")
        return failed

    def _cancel_open_invoice(self, invoice, invoice_lines):
        invoice.button_draft()
        # Multi contracts invoices should delete just their lines
        remaining_lines = invoice.invoice_line_ids.filtered(
            lambda invl: not invl.contract_id or invl.contract_id not in self
        )
        if remaining_lines:
            invoice.write(
                {
                    "invoice_line_ids": [(2, invl.id) for invl in invoice_lines],
                    "payment_mode_id": invoice.payment_mode_id.id,
                }
            )
            # Set back in open state
            invoice.action_post()
        else:
            # The invoice would be empty if we remove the lines
            invoice.button_cancel()

    def _report_uncancelled_invoices(self, skipped, failed):
        """An incomplete cleanup used to abort silently in a queue job and
        leave the sponsor with open invoices: make it visible instead."""
        if not skipped and not failed:
            return
        for contract in self:
            notes = []
            own_skipped = contract._own_invoices(skipped)
            if own_skipped:
                notes.append(
                    _("Locked accounting period, left untouched: %s")
                    % escape(", ".join(own_skipped.mapped("name")))
                )
            for moves, error in failed:
                own_failed = contract._own_invoices(moves)
                if own_failed:
                    notes.append(
                        _("Could not be cancelled (%(error)s): %(invoices)s")
                        % {
                            "error": escape(str(error)),
                            "invoices": escape(", ".join(own_failed.mapped("name"))),
                        }
                    )
            if not notes:
                continue
            _logger.warning(
                "Invoice cleanup incomplete on contract %s: %s",
                contract.id,
                " | ".join(notes),
            )
            body = (
                _("Invoice cleanup incomplete:")
                + "<ul><li>"
                + "</li><li>".join(notes)
                + "</li></ul>"
            )
            responsible = contract.with_company(
                contract.company_id
            )._invoice_cleanup_responsible()
            contract.message_post(body=body)
            contract.activity_schedule(
                "mail.mail_activity_data_todo",
                summary=_("Invoice cleanup incomplete"),
                note=body,
                user_id=responsible.id,
            )

    def _own_invoices(self, moves):
        """The given moves that carry a line of this contract."""
        self.ensure_one()
        return moves.filtered(lambda move: self in move.invoice_line_ids.contract_id)

    def _invoice_cleanup_responsible(self):
        """Who has to deal with the invoices we could not cancel."""
        user_id = (
            self.env["res.config.settings"]
            .sudo()
            .get_param_multi_company("recurring_contract.invoice_cleanup_user_id")
        )
        user = self.env["res.users"].browse(int(user_id)).exists() if user_id else None
        return user or self.env.user

    def _filter_paid_invoices_to_cancel(self):
        """
        Returns the paid invoices of the contract that needs to be cancelled,
        when the contract is finished.
        By default, we offer the last invoice, taking into consideration the
        'blocking day parameter'.
        :return: <account.move.line> recordset
        """
        res = self.env["account.move.line"]
        inv_block_day = self.env["res.config.settings"].get_param_multi_company(
            "recurring_contract.invoice_block_day"
        )
        for contract in self.filtered("end_date"):
            since_date = contract.end_date.date().replace(day=1)
            if inv_block_day and contract.end_date.day >= int(inv_block_day):
                since_date += relativedelta(months=1)
            res |= contract.invoice_line_ids.filtered(
                lambda invl, sd=since_date: invl.payment_state in ("paid", "in_payment")
                and invl.due_date >= sd
            )
        return res

    def _filter_open_invoices_to_cancel(self):
        """
        Returns the open invoices of the contract that needs to be cancelled,
        when the contract is finished.
        :return: <account.move.line> recordset
        """
        return self.mapped("invoice_line_ids").filtered(
            lambda invl: invl.payment_state not in ("paid", "in_payment")
            and invl.parent_state == "posted"
        )

    def _updt_invoices_rc(self, vals):
        """
        It updates the invoices for a contract when the contract is updated

        :param vals: the values that are being updated on the contract
        """
        data_invs = {}
        if "partner_id" in vals:
            data_invs = self.mapped("open_invoice_ids")._build_invoices_data(
                partner_id=vals["partner_id"]
            )
        if "contract_line_ids" in vals:
            data_invs = self.mapped("open_invoice_ids")._build_invoices_data(
                contracts=self
            )
        if "group_id" in vals:
            group = self.mapped("group_id")
            group.ensure_one()
            group_data = self.mapped("open_invoice_ids")._build_invoices_data(
                ref=group.ref, pay_mode_id=group.payment_mode_id
            )
            for inv_name, inv_data in group_data.items():
                if inv_name in data_invs:
                    data_invs[inv_name].update(inv_data)
                else:
                    data_invs[inv_name] = inv_data
        if data_invs:
            self.mapped("open_invoice_ids").update_open_invoices(data_invs)

    def _activatable_contracts(self):
        """Activate contract if it is waiting for payment."""
        return self.filtered(lambda c: c.state == "waiting")
