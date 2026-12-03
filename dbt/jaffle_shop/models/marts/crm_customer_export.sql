-- Demo mart (added by lineage-copilot): reverse-ETL feed for the CRM (contains PII).
with customers as (

    select * from {{ ref('customers') }}

),

segments as (

    select * from {{ ref('customer_segments') }}

),

final as (

    select
        customers.customer_id,
        customers.first_name || ' ' || customers.last_name as full_name,
        segments.value_segment,
        customers.number_of_orders,
        customers.most_recent_order as last_order_date

    from customers

    left join segments
        on customers.customer_id = segments.customer_id

)

select * from final
