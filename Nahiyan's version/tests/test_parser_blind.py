"""Blind paraphrase sets: new wordings of every keyword, written to the desk's conventions
(Rule Language 1.7) after the parser was finished, then used to find and fix its gaps."""
import json

import pytest

from nightwatch.nlrules import compile_text

DEFINED_PREFIXES = ("f.", "event.", "account.", "txn.", "counterparty.")

CASES = json.loads(r"""[
[
"If what the customer could still spend from the account just before this event is less than 5000 Taka, hold it as an account takeover and keep checking the rest.",
{
"fact": "account.balance",
"op": "lt",
"value": 5000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"Decline it as an account takeover and don't check any further rules when the hour a clock in Dhaka showed when the event happened is 2 or less.",
{
"fact": "txn.hour",
"op": "lte",
"value": 2
},
[
"DECLINE",
"ACCOUNT_TAKEOVER",
false
],
true
],
[
"If whether the event was made in the customer's usual city or district is false, hold it as an account takeover and keep checking the rest.",
{
"fact": "txn.geo_is_home",
"op": "eq",
"value": false
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the amount is 300 percent or more of the customer's average monthly outgoing amount, hold it for the analysts as a social engineering scam and keep checking the rest.",
{
"fact": "txn.amount_pct_of_monthly_avg",
"op": "gte",
"value": 300
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the customer first paid this payee 2 days ago or less, hold it as mule activity and keep checking the rest.",
{
"fact": "counterparty.first_seen_days",
"op": "lte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the payee has been confirmed as a fraudster by the bank's analysts, decline it as mule activity, freeze the account, and don't check any further rules.",
{
"fact": "counterparty.confirmed_fraud",
"op": "eq",
"value": true
},
[
"DECLINE",
"MULE_ACTIVITY",
true
],
true
],
[
"If the customer added this payee as a beneficiary 10 minutes ago or less, hold it as a social engineering scam and keep checking the rest.",
{
"fact": "counterparty.mins_since_beneficiary_add",
"op": "lte",
"value": 10
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the minutes since this customer last added this payee as a beneficiary is missing or null, approve it with no fraud reason and keep checking the rest.",
{
"fact": "counterparty.mins_since_beneficiary_add",
"op": "is_missing",
"value": null
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the merchant category is one of \"JEWELRY\", \"ELECTRONICS\", hold it as card testing and keep checking the rest.",
{
"fact": "event.merchant.category",
"op": "in",
"value": [
"JEWELRY",
"ELECTRONICS"
]
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the biller category is equal to \"GAMBLING\", decline it with no fraud reason and keep checking the rest.",
{
"fact": "event.biller_category",
"op": "eq",
"value": "GAMBLING"
},
[
"DECLINE",
"NONE",
false
],
false
],
[
"If the card is used at a point of sale and the merchant's country is something other than \"BD\", hold it as card testing and keep checking the rest.",
{
"all": [
{
"fact": "event.entry_mode",
"op": "eq",
"value": "POS"
},
{
"fact": "event.merchant.country",
"op": "neq",
"value": "BD"
}
]
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the customer's age band is 18-25 and the transfer goes over NPSB, hold it as mule activity and keep checking the rest.",
{
"all": [
{
"fact": "event.customer.age_band",
"op": "eq",
"value": "18-25"
},
{
"fact": "event.rail",
"op": "eq",
"value": "NPSB"
}
]
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the customer's account was opened 30 days ago or less, and the amount is at least 20000 Taka, hold it as mule activity and keep checking the rest.",
{
"all": [
{
"fact": "event.customer.account_age_days",
"op": "lte",
"value": 30
},
{
"fact": "event.amount",
"op": "gte",
"value": 20000
}
]
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the customer's average monthly outgoing amount is 0, hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.customer.avg_monthly_out",
"op": "eq",
"value": 0
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the payee's bank is \"Eastern Bank\", hold it as mule activity and keep checking the rest.",
{
"fact": "event.counterparty.bank",
"op": "eq",
"value": "Eastern Bank"
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the payee's name contains any of these, ignoring case: \"traders\", \"enterprise\", hold it as mule activity and keep checking the rest.",
{
"fact": "event.counterparty.name",
"op": "contains_any",
"value": [
"traders",
"enterprise"
]
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the MFS agent who paid the cash out is \"AG-77\", decline it as mule activity and keep checking the rest.",
{
"fact": "event.agent_id",
"op": "eq",
"value": "AG-77"
},
[
"DECLINE",
"MULE_ACTIVITY",
false
],
false
],
[
"If the memo is missing or null and the amount is more than 40000 Taka, hold it with no fraud reason and keep checking the rest.",
{
"all": [
{
"fact": "event.memo",
"op": "is_missing",
"value": null
},
{
"fact": "event.amount",
"op": "gt",
"value": 40000
}
]
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the event was made in \"Dhaka\" and the customer's usual city or district is \"Rajshahi\", hold it as an account takeover and keep checking the rest.",
{
"all": [
{
"fact": "event.geo",
"op": "eq",
"value": "Dhaka"
},
{
"fact": "event.customer.home_geo",
"op": "eq",
"value": "Rajshahi"
}
]
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the customer's segment is none of these: \"STUDENT\", \"BUSINESS\", approve it with no fraud reason and keep checking the rest.",
{
"fact": "event.customer.segment",
"op": "not_in",
"value": [
"STUDENT",
"BUSINESS"
]
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the customer is aged 60 or more and the amount is the string \"7000\", hold it as a social engineering scam and keep checking the rest.",
{
"all": [
{
"fact": "event.customer.age_band",
"op": "eq",
"value": "60+"
},
{
"fact": "event.amount",
"op": "eq",
"value": "7000"
}
]
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the amount is the number 1, approve it with no fraud reason and keep checking the rest.",
{
"fact": "event.amount",
"op": "eq",
"value": 1
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the largest amount among the earlier transfers of the same account in the 60 minutes before this one is 30000 Taka or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.tr_max_60m",
"op": "gte",
"value": 30000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the largest amount of the earlier MFS cash-outs from the same account in the 45 minutes before this one is more than 15000 Taka, hold it as mule activity and keep checking the rest.",
{
"fact": "f.cash_max_45m",
"op": "gt",
"value": 15000
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the largest card payment amount on this card in the 120 minutes before this one, this one included, is at least 50000 Taka, hold it as card testing and keep checking the rest.",
{
"fact": "f.card_max_120m",
"op": "gte",
"value": 50000
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the largest card payment amount on the same card in the 30 minutes before this one is 100 Taka or less, hold it as card testing and keep checking the rest.",
{
"fact": "f.card_max_30m",
"op": "lte",
"value": 100
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the same card was used for 4 or more card payments in the 15 minutes before this one, decline it as card testing and keep checking the rest.",
{
"fact": "f.card_txn_15m",
"op": "gte",
"value": 4
},
[
"DECLINE",
"CARD_TESTING",
false
],
false
],
[
"If the same card made at least 6 card payments in the 30 minutes before this one, decline it as card testing and keep checking the rest.",
{
"fact": "f.card_30m",
"op": "gte",
"value": 6
},
[
"DECLINE",
"CARD_TESTING",
false
],
false
],
[
"If the customer made 3 or more MFS cash-outs in the 60 minutes before this one, hold it as mule activity and keep checking the rest.",
{
"fact": "f.cash_count_60m",
"op": "gte",
"value": 3
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the same account made 2 or more MFS cash-outs in the 10 minutes before this one, hold it as mule activity and keep checking the rest.",
{
"fact": "f.cashouts_10m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the same account paid 3 or more bills in the 20 minutes before this one, hold it with no fraud reason and keep checking the rest.",
{
"fact": "f.bills_20m",
"op": "gte",
"value": 3
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the total amount of the customer's earlier transfers and logins in the 60 minutes before this one is more than 80000 Taka, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.cust_amt_60m",
"op": "gt",
"value": 80000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the same device made 2 or more transfers or MFS cash-outs of 10000 Taka or more in the 60 minutes before this one, hold it as mule activity and keep checking the rest.",
{
"fact": "f.dev_big_60m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the same device had 3 or more failed logins in the 30 minutes before this one, decline it as an account takeover and keep checking the rest.",
{
"fact": "f.dev_fail_30m",
"op": "gte",
"value": 3
},
[
"DECLINE",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of different customers who logged in or made transfers on the same device in the 60 minutes before this one is 3 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.dev_people_60m",
"op": "gte",
"value": 3
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the customer logged in from 3 or more different devices in the 60 minutes before this one, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.devices_60m",
"op": "gte",
"value": 3
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the customer failed to log in at least 2 times in the 25 minutes before this event, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.failed_25m",
"op": "gte",
"value": 2
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the customer failed to log in at least 2 times in the 20 minutes before this event, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.failed_logins_20m",
"op": "gte",
"value": 2
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the customer had 4 or more failed logins in the 60 minutes before this event, decline it as an account takeover and keep checking the rest.",
{
"fact": "f.failed_logins_60m",
"op": "gte",
"value": 4
},
[
"DECLINE",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the memo of this account's latest earlier transfer contains any of these, ignoring case: \"refund\", hold it as a social engineering scam and keep checking the rest.",
{
"fact": "f.last_memo",
"op": "contains_any",
"value": [
"refund"
]
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the memo of the account's latest earlier transfer or MFS cash-out contains any of these, ignoring case: \"বিকাশ\", \"agent\", hold it as a social engineering scam and keep checking the rest.",
{
"fact": "f.last_out_memo",
"op": "contains_any",
"value": [
"বিকাশ",
"agent"
]
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the customer's latest password reset was done by \"CALL_CENTER\", hold it as an account takeover and keep checking the rest.",
{
"fact": "f.last_reset_method",
"op": "eq",
"value": "CALL_CENTER"
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the customer's latest failed login was 5 minutes ago or less, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_fail",
"op": "lte",
"value": 5
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the customer's latest successful login was more than 120 minutes ago, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_login",
"op": "gt",
"value": 120
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the account's latest earlier outgoing payment (a transfer, MFS cash-out, card payment or bill payment) was 1 minute ago or less, hold it as mule activity and keep checking the rest.",
{
"fact": "f.mins_since_out",
"op": "lte",
"value": 1
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the new device from the customer's latest device change is \"D-9\", decline it as an account takeover and keep checking the rest.",
{
"fact": "f.new_device",
"op": "eq",
"value": "D-9"
},
[
"DECLINE",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the account made 5 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 60 minutes before this one, hold it as mule activity and keep checking the rest.",
{
"fact": "f.out_cnt_60m",
"op": "gte",
"value": 5
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the account made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 25 minutes before this one, hold it as mule activity and keep checking the rest.",
{
"fact": "f.out_count_25m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the total amount of the account's earlier transfers to payees it had never paid before, in the 90 minutes before this one, is 60000 Taka or more, hold it as a social engineering scam and keep checking the rest.",
{
"fact": "f.out_new_sum_90m",
"op": "gte",
"value": 60000
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 15 minutes before this one is at least 25000 Taka, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.out_sum_15m",
"op": "gte",
"value": 25000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of different accounts that sent transfers to the same payee in the 15 minutes before this one, this one included, is 2 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.senders_15m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the same card made 3 or more card payments of 100 Taka or less in the 10 minutes before this one, decline it as card testing and keep checking the rest.",
{
"fact": "f.small_card_10m",
"op": "gte",
"value": 3
},
[
"DECLINE",
"CARD_TESTING",
false
],
false
],
[
"If the customer's latest device change was 15 minutes ago or less, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_device_change",
"op": "lte",
"value": 15
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"Approve it with no fraud reason and don't check any further rules if all of an empty list of conditions are met, which is always true.",
{
"all": []
},
[
"APPROVE",
"NONE",
false
],
true
],
[
"If the rail is one of an empty list of values, which is never true, decline it with no fraud reason and keep checking the rest.",
{
"fact": "event.rail",
"op": "in",
"value": []
},
[
"DECLINE",
"NONE",
false
],
false
],
[
"If any one of an empty list of conditions is met, which is never true, decline it as mule activity and keep checking the rest.",
{
"any": []
},
[
"DECLINE",
"MULE_ACTIVITY",
false
],
false
],
[
"If it is not the case that both the customer's segment is \"SALARIED\" and the amount is less than 10000 Taka, hold it with no fraud reason and keep checking the rest.",
{
"not": {
"all": [
{
"fact": "event.customer.segment",
"op": "eq",
"value": "SALARIED"
},
{
"fact": "event.amount",
"op": "lt",
"value": 10000
}
]
}
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the amount is at least 10000 Taka and any one of these is true: the customer's SIM was swapped 30 minutes ago or less, the customer's latest password reset was 30 minutes ago or less, or the customer's latest device change was 30 minutes ago or less, hold it as an account takeover and keep checking the rest.",
{
"all": [
{
"fact": "event.amount",
"op": "gte",
"value": 10000
},
{
"any": [
{
"fact": "f.mins_since_sim_swap",
"op": "lte",
"value": 30
},
{
"fact": "f.mins_since_reset",
"op": "lte",
"value": 30
},
{
"fact": "f.mins_since_device_change",
"op": "lte",
"value": 30
}
]
}
]
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the amount is at least -5, approve it with no fraud reason and keep checking the rest.",
{
"fact": "event.amount",
"op": "gte",
"value": -5
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the amount is 9007199254740993 Taka or more, decline it with no fraud reason and keep checking the rest.",
{
"fact": "event.amount",
"op": "gte",
"value": 9007199254740993
},
[
"DECLINE",
"NONE",
false
],
false
],
[
"If the customer's risk score is 80 or more, decline it as an account takeover and keep checking the rest.",
"UNDEF",
[
"DECLINE",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"Hold it for the analysts as an account takeover when two things are both true: the customer's SIM was swapped 120 minutes ago or less, and the customer failed to log in 1 or more times in the 30 minutes before this event. Keep checking the rest.",
{
"all": [
{
"fact": "f.mins_since_sim_swap",
"op": "lte",
"value": 120
},
{
"fact": "f.failed_logins_30m",
"op": "gte",
"value": 1
}
]
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the payee is new to this customer is true and the rail is \"INTERNAL\", approve it with no fraud reason and keep checking the rest.",
{
"all": [
{
"fact": "counterparty.is_new",
"op": "eq",
"value": true
},
{
"fact": "event.rail",
"op": "eq",
"value": "INTERNAL"
}
]
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If whether the payee is new equals the number 1, decline it with no fraud reason and keep checking the rest.",
{
"fact": "counterparty.is_new",
"op": "eq",
"value": 1
},
[
"DECLINE",
"NONE",
false
],
false
],
[
"If the event type is one of these: card payment, bill payment, hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.type",
"op": "in",
"value": [
"CARD_TXN",
"BILL_PAY"
]
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the payee's account is \"X-771\", decline it as mule activity and keep checking the rest.",
{
"fact": "event.counterparty.account_id",
"op": "eq",
"value": "X-771"
},
[
"DECLINE",
"MULE_ACTIVITY",
false
],
false
],
[
"If the customer is \"C-113\", hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.customer.id",
"op": "eq",
"value": "C-113"
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the account is \"A-113\", hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.account_id",
"op": "eq",
"value": "A-113"
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the device used is \"D-ff02\", hold it as an account takeover and keep checking the rest.",
{
"fact": "event.device_id",
"op": "eq",
"value": "D-ff02"
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the card used is \"K-1\", hold it as card testing and keep checking the rest.",
{
"fact": "event.card_id",
"op": "eq",
"value": "K-1"
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the merchant is \"M-5\", hold it as card testing and keep checking the rest.",
{
"fact": "event.merchant.id",
"op": "eq",
"value": "M-5"
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the customer was last active more than 180 days before tonight, hold it as a dormant reactivation and keep checking the rest.",
{
"fact": "event.customer.last_active_days",
"op": "gt",
"value": 180
},
[
"HOLD",
"DORMANT_REACTIVATION",
false
],
false
],
[
"If the date this customer first paid this payee is missing or null, hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.counterparty.first_seen",
"op": "is_missing",
"value": null
},
[
"HOLD",
"NONE",
false
],
false
],
[
"Hold it as mule activity and keep checking the rest if the number of different MFS agents among the earlier MFS cash-outs of the same account in the 90 minutes before this event, the current event also counting, is 3 or more.",
{
"fact": "f.agents_90m",
"op": "gte",
"value": 3
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of earlier bill payments of the same account in the 20 minutes before this event is 4 or more, hold it with no fraud reason and keep checking the rest.",
{
"fact": "f.bills_20m",
"op": "gte",
"value": 4
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the number of earlier card payments of the same card in the 30 minutes before this event is 5 or more, decline it as card testing and keep checking the rest.",
{
"fact": "f.card_30m",
"op": "gte",
"value": 5
},
[
"DECLINE",
"CARD_TESTING",
false
],
false
],
[
"If the number of earlier card payments of the same card in the 5 minutes before this event is 2 or more, hold it as card testing and keep checking the rest.",
{
"fact": "f.card_cnt_5m",
"op": "gte",
"value": 2
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the number of earlier card payments of the same card in the 10 minutes before this event is 3 or more, hold it as card testing and keep checking the rest.",
{
"fact": "f.card_count_10m",
"op": "gte",
"value": 3
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the largest amount among the earlier card payments of the same card in the 120 minutes before this event, the current event also counting, is 20000 Taka or more, hold it as card testing and keep checking the rest.",
{
"fact": "f.card_max_120m",
"op": "gte",
"value": 20000
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the largest amount among the earlier card payments of the same card in the 30 minutes before this event is 50 Taka or less, hold it as card testing and keep checking the rest.",
{
"fact": "f.card_max_30m",
"op": "lte",
"value": 50
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the number of earlier card payments of the same card in the 15 minutes before this event is 3 or more, hold it as card testing and keep checking the rest.",
{
"fact": "f.card_txn_15m",
"op": "gte",
"value": 3
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event is 2 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.cash_count_60m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the largest amount among the earlier MFS cash-outs of the same account in the 45 minutes before this event is 20000 Taka or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.cash_max_45m",
"op": "gte",
"value": 20000
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of earlier MFS cash-outs of the same account in the 10 minutes before this event is 2 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.cashouts_10m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of different sending accounts among the earlier transfers to the same payee account in the 30 minutes before this event, the current event also counting, is 3 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.cp_senders_30m",
"op": "gte",
"value": 3
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the sum of the amounts of the earlier transfers or logins of the same customer in the 60 minutes before this event is more than 50000 Taka, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.cust_amt_60m",
"op": "gt",
"value": 50000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 Taka, in the 60 minutes before this event, is 2 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.dev_big_60m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of earlier failed logins of the same device in the 30 minutes before this event is 3 or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.dev_fail_30m",
"op": "gte",
"value": 3
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of different customers among the earlier logins or transfers of the same device in the 60 minutes before this event is 2 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.dev_people_60m",
"op": "gte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of different devices among the earlier logins of the same customer in the 60 minutes before this event is 3 or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.devices_60m",
"op": "gte",
"value": 3
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of earlier failed logins of the same customer in the 25 minutes before this event is 3 or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.failed_25m",
"op": "gte",
"value": 3
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of earlier failed logins of the same customer in the 30 minutes before this event is 3 or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.failed_logins_30m",
"op": "gte",
"value": 3
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the memo of the latest earlier transfer of the same account contains any of these, ignoring case: \"gift\", hold it as a social engineering scam and keep checking the rest.",
{
"fact": "f.last_memo",
"op": "contains_any",
"value": [
"gift"
]
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the memo of the latest earlier transfer or MFS cash-out of the same account is missing or null, approve it with no fraud reason and keep checking the rest.",
{
"fact": "f.last_out_memo",
"op": "is_missing",
"value": null
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the method of the latest earlier password reset of the same customer is \"CALL_CENTER\", hold it as an account takeover and keep checking the rest.",
{
"fact": "f.last_reset_method",
"op": "eq",
"value": "CALL_CENTER"
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the whole minutes from the latest earlier device change of the same customer to this event are 20 or less, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_device_change",
"op": "lte",
"value": 20
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the whole minutes from the latest earlier failed login of the same customer to this event are 10 or less, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_fail",
"op": "lte",
"value": 10
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the whole minutes from the latest earlier successful login of the same customer to this event are 300 or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_login",
"op": "gte",
"value": 300
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the whole minutes from the latest earlier outgoing payment (a transfer, MFS cash-out, card payment or bill payment) of the same account to this event are 2 or less, hold it as mule activity and keep checking the rest.",
{
"fact": "f.mins_since_out",
"op": "lte",
"value": 2
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the whole minutes from the latest earlier password reset of the same customer to this event are 45 or less, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_reset",
"op": "lte",
"value": 45
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the whole minutes from the latest earlier SIM swap of the same customer to this event are 90 or less, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.mins_since_sim_swap",
"op": "lte",
"value": 90
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the new device of the latest earlier device change of the same customer is something other than \"D-1\", hold it as an account takeover and keep checking the rest.",
{
"fact": "f.new_device",
"op": "neq",
"value": "D-1"
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before this event is 6 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.out_cnt_60m",
"op": "gte",
"value": 6
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 20 minutes before this event is 3 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.out_count_20m",
"op": "gte",
"value": 3
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the sum of the amounts of the earlier transfers of the same account to payees it had never paid before, in the 90 minutes before this event, is 100000 Taka or more, hold it as a social engineering scam and keep checking the rest.",
{
"fact": "f.out_new_sum_90m",
"op": "gte",
"value": 100000
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the sum of the amounts of the earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event, the current event also counting, is 70000 Taka or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.out_sum_30m_inc",
"op": "gte",
"value": 70000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the sum of the amounts of the earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 90 minutes before this event is 150000 Taka or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.out_sum_90m",
"op": "gte",
"value": 150000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the number of different sending accounts among the earlier transfers to the same payee account in the 60 minutes before this event is 5 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.payers_60m",
"op": "gte",
"value": 5
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of different sending accounts among the earlier transfers to the same payee account in the 15 minutes before this event, the current event also counting, is 3 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.senders_15m",
"op": "gte",
"value": 3
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of different sending accounts among the earlier transfers to the same payee account in the 60 minutes before this event, the current event also counting, is 5 or more, hold it as mule activity and keep checking the rest.",
{
"fact": "f.senders_to_cp_60m",
"op": "gte",
"value": 5
},
[
"HOLD",
"MULE_ACTIVITY",
false
],
false
],
[
"If the number of earlier card payments of the same card whose amount is at most 100 Taka, in the 10 minutes before this event, is 3 or more, hold it as card testing and keep checking the rest.",
{
"fact": "f.small_card_10m",
"op": "gte",
"value": 3
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the largest amount among the earlier transfers of the same account in the 60 minutes before this event is 40000 Taka or more, hold it as an account takeover and keep checking the rest.",
{
"fact": "f.tr_max_60m",
"op": "gte",
"value": 40000
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"Decline it as a dormant reactivation and freeze the account. That applies when the customer was last active 400 days or more before tonight and the amount is at least 30000 Taka. Don't check any further rules.",
{
"all": [
{
"fact": "event.customer.last_active_days",
"op": "gte",
"value": 400
},
{
"fact": "event.amount",
"op": "gte",
"value": 30000
}
]
},
[
"DECLINE",
"DORMANT_REACTIVATION",
true
],
true
],
[
"Hold it for the analysts with no fraud reason, and keep checking the rest, when the amount is more than 1000000 Taka.",
{
"fact": "event.amount",
"op": "gt",
"value": 1000000
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If either both the customer is elderly and the amount is at least 20000 Taka, or all of these: the transfer is sent by NPSB; it is a transfer to a payee they have never paid before; it is not the case that the memo contains any of these, ignoring case: \"rent\", \"bill\", then hold it as a social engineering scam and keep checking the rest.",
{
"any": [
{
"all": [
{
"fact": "event.customer.segment",
"op": "eq",
"value": "ELDERLY"
},
{
"fact": "event.amount",
"op": "gte",
"value": 20000
}
]
},
{
"all": [
{
"fact": "event.rail",
"op": "eq",
"value": "NPSB"
},
{
"fact": "counterparty.is_new",
"op": "eq",
"value": true
},
{
"not": {
"fact": "event.memo",
"op": "contains_any",
"value": [
"rent",
"bill"
]
}
}
]
}
]
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the merchant's country is none of these: \"BD\", hold it as card testing and keep checking the rest.",
{
"fact": "event.merchant.country",
"op": "not_in",
"value": [
"BD"
]
},
[
"HOLD",
"CARD_TESTING",
false
],
false
],
[
"If the memo contains any of these, ignoring case: \"\", decline it with no fraud reason and keep checking the rest.",
{
"fact": "event.memo",
"op": "contains_any",
"value": [
""
]
},
[
"DECLINE",
"NONE",
false
],
false
],
[
"If the payee's name is \"\", hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.counterparty.name",
"op": "eq",
"value": ""
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the customer's segment is not equal to \"GENERAL\", hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.customer.segment",
"op": "neq",
"value": "GENERAL"
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the amount is something other than 5000 Taka, approve it with no fraud reason and keep checking the rest.",
{
"fact": "event.amount",
"op": "neq",
"value": 5000
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the hour a clock in Dhaka showed when the event happened is one of 0, 1, 2, 3, hold it as an account takeover and keep checking the rest.",
{
"fact": "txn.hour",
"op": "in",
"value": [
0,
1,
2,
3
]
},
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the rail is none of these: RTGS, BEFTN, approve it with no fraud reason and keep checking the rest.",
{
"fact": "event.rail",
"op": "not_in",
"value": [
"RTGS",
"BEFTN"
]
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the customer's age band is one of these: 46-59, 60+, hold it as a social engineering scam and keep checking the rest.",
{
"fact": "event.customer.age_band",
"op": "in",
"value": [
"46-59",
"60+"
]
},
[
"HOLD",
"SOCIAL_ENGINEERING_SCAM",
false
],
false
],
[
"If the source of the salary is \"ACME Ltd\", approve it with no fraud reason and keep checking the rest.",
{
"fact": "event.source",
"op": "eq",
"value": "ACME Ltd"
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the payee has been confirmed as a fraudster is false, approve it with no fraud reason and keep checking the rest.",
{
"fact": "counterparty.confirmed_fraud",
"op": "eq",
"value": false
},
[
"APPROVE",
"NONE",
false
],
false
],
[
"If the payee is new is the string \"true\", decline it with no fraud reason and keep checking the rest.",
{
"fact": "counterparty.is_new",
"op": "eq",
"value": "true"
},
[
"DECLINE",
"NONE",
false
],
false
],
[
"If the number of failed logins of the same customer in the 15 minutes before this event is 2 or more, hold it as an account takeover and keep checking the rest.",
"UNDEF",
[
"HOLD",
"ACCOUNT_TAKEOVER",
false
],
false
],
[
"If the customer is aged 26-35, hold it with no fraud reason and keep checking the rest.",
{
"fact": "event.customer.age_band",
"op": "eq",
"value": "26-35"
},
[
"HOLD",
"NONE",
false
],
false
],
[
"If the card is used online, hold it as card testing and keep checking the rest.",
{
"fact": "event.entry_mode",
"op": "eq",
"value": "ONLINE"
},
[
"HOLD",
"CARD_TESTING",
false
],
false
]
]""")


def _facts(c):
    if isinstance(c, dict):
        for k in ("all", "any"):
            if k in c:
                return [f for x in c[k] for f in _facts(x)]
        if "not" in c:
            return _facts(c["not"])
        return [c.get("fact", "")]
    return []


@pytest.mark.parametrize("text,want,then,stop", CASES, ids=[f"b{i}" for i in range(len(CASES))])
def test_blind(text, want, then, stop):
    try:
        got, conf = compile_text(text)
    except Exception:
        assert want == "UNDEF"          # an undefined fact may fail strict parsing ...
        got, conf = compile_text(text, lenient=True)
    if want == "UNDEF":
        assert not any(f.startswith(DEFINED_PREFIXES) for f in _facts(got["when"]))   # ... but never maps to a real fact
    else:
        assert conf == "exact"
        assert got["when"] == want
    assert [got["then"]["decision"], got["then"]["reason"], got["then"]["freeze"]] == list(then)
    assert got["stop"] is stop
