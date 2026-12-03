-- Demo mart (added by lineage-copilot): value segments for the growth team.
with customers as (

    select * from {{ ref('customers') }}

),

final as (

    select
        customer_id,
        customer_lifetime_value,
        number_of_orders,
        case
            when customer_lifetime_value >= 100 then 'high_value'
            when customer_lifetime_value >= 30 then 'mid_value'
            when customer_lifetime_value > 0 then 'low_value'
            else 'no_purchase'
        end as value_segment,
        customer_lifetime_value / nullif(number_of_orders, 0) as avg_order_value

    from customers

)

select * from final
