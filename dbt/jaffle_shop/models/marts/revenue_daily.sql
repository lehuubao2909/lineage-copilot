-- Demo mart (added by lineage-copilot): daily revenue by payment method.
with orders as (

    select * from {{ ref('orders') }}

),

final as (

    select
        order_date,
        count(order_id) as order_count,
        sum(amount) as total_revenue,
        sum(credit_card_amount) as credit_card_revenue,
        sum(coupon_amount) as coupon_revenue,
        sum(bank_transfer_amount + gift_card_amount) as other_revenue,
        sum(case when status = 'returned' then amount else 0 end) as returned_revenue

    from orders

    group by order_date

)

select * from final
